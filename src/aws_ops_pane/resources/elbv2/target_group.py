"""elbv2.target-group (docs/specs/08-resource-catalog.md §3.2)."""

from collections.abc import Collection, Iterable, Sequence
from typing import Any

from aws_ops_pane.core.adapter import (
    ColumnDef,
    DetailTable,
    FetchContext,
    RelationDef,
    ResourceAdapter,
    name_column,
    ref_column,
    tags_column,
)
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.elbv2.common import (
    LOAD_BALANCER,
    TARGET_GROUP,
    elb_resource,
    fetch_tags,
    for_each,
    paginate,
)
from aws_ops_pane.resources.elbv2.tagging import ElbTagsMutator

_ENI = "ec2.network-interface"
_TARGET_TYPES = {"instance": "ec2.instance", "alb": LOAD_BALANCER}


def _targets(res: Resource) -> list[dict[str, Any]]:
    return res.raw.get("TargetHealthDescriptions") or []


def _state(target: dict[str, Any]) -> str:
    return str((target.get("TargetHealth") or {}).get("State", "?"))


def registered_targets(res: Resource) -> list[dict[str, Any]]:
    """Targets being deregistered are still listed for a while; they do not count."""
    return [target for target in _targets(res) if _state(target) != "draining"]


def _health(res: Resource, _graph: ResourceGraph) -> str:
    """``healthy / total``."""
    states = [_state(target) for target in _targets(res)]
    return f"{states.count('healthy')} / {len(states)}"


def _health_check(res: Resource, _graph: ResourceGraph) -> str | None:
    """``HTTP:traffic-port/health (200)``."""
    raw = res.raw
    if not raw.get("HealthCheckEnabled", True) or not raw.get("HealthCheckProtocol"):
        return None
    text = f"{raw['HealthCheckProtocol']}:{raw.get('HealthCheckPort', '?')}"
    text += raw.get("HealthCheckPath") or ""
    matcher = raw.get("Matcher") or {}
    codes = matcher.get("HttpCode") or matcher.get("GrpcCode")
    return f"{text} ({codes})" if codes else text


def _target_ids(target_type: str, res: Resource) -> list[str]:
    if res.raw.get("TargetType") != target_type:
        return []
    return [str(target["Target"]["Id"]) for target in _targets(res)]


def _target_enis(res: Resource, graph: ResourceGraph) -> list[str]:
    """Network interfaces holding a target's IP address, in the VPC of the group."""
    addresses = set(_target_ids("ip", res))
    if not addresses:
        return []
    return [
        eni.key.id
        for eni in graph.resources(_ENI)
        if eni.raw.get("VpcId") == res.raw.get("VpcId")
        and any(
            item.get("PrivateIpAddress") in addresses
            for item in eni.raw.get("PrivateIpAddresses") or []
        )
    ]


@register
class TargetGroupAdapter(ResourceAdapter):
    type_id = TARGET_GROUP
    service = "elbv2"
    title = "view.elbv2.target-group"
    category = "nav.load_balancing"
    mutator = ElbTagsMutator()
    columns = (
        name_column(),
        ColumnDef("protocol", "col.protocol", "Protocol", priority=60, max_width=8),
        ColumnDef("port", "col.port", "Port", kind="number", priority=65, max_width=6),
        ColumnDef("target_type", "col.target_type", "TargetType", max_width=10),
        ColumnDef("health", "col.health", _health, priority=80, min_width=7, max_width=15),
        ref_column("vpc", "col.vpc", "vpc", priority=45),
        ColumnDef("health_check", "col.health_check", _health_check, default=False),
        ref_column("load_balancers", "col.load_balancer", "load_balancers", default=False),
        ColumnDef("arn", "col.arn", "TargetGroupArn", default=False, max_width=80),
        tags_column(),
    )
    relations = (
        RelationDef("vpc", "ec2.vpc", "VpcId", reverse="target_groups"),
        RelationDef("load_balancers", LOAD_BALANCER, "LoadBalancerArns[]", reverse="target_groups"),
        RelationDef(
            "target_instances",
            _TARGET_TYPES["instance"],
            lambda res, _graph: _target_ids("instance", res),
            reverse="target_groups",
        ),
        RelationDef("target_enis", _ENI, _target_enis, reverse="target_groups"),
        RelationDef(
            "target_load_balancers",
            _TARGET_TYPES["alb"],
            lambda res, _graph: _target_ids("alb", res),
            reverse="targeted_by",
        ),
    )

    set_like_paths = ("LoadBalancerArns", "Targets")

    def fetch(self, ctx: FetchContext) -> Iterable[Resource]:
        return self._with_health(ctx, list(self._describe(ctx)))

    def fetch_ids(self, ctx: FetchContext, ids: Collection[str]) -> Iterable[Resource]:
        found = for_each(sorted(ids), lambda arn: list(self._describe(ctx, TargetGroupArns=[arn])))
        return self._with_health(ctx, found)

    def snapshot(self, res: Resource) -> dict[str, Any]:
        """The registered targets without their health, which changes by itself."""
        rest = {key: value for key, value in res.raw.items() if key != "TargetHealthDescriptions"}
        return {**rest, "Targets": [target["Target"] for target in registered_targets(res)]}

    def _describe(self, ctx: FetchContext, **params: Any) -> Iterable[Any]:
        return paginate(ctx, "describe_target_groups", "TargetGroups", **params)

    def _with_health(self, ctx: FetchContext, found: list[Any]) -> Iterable[Resource]:
        tags = fetch_tags(ctx, [raw["TargetGroupArn"] for raw in found])
        client = ctx.client("elbv2")

        def with_health(raw: dict[str, Any]) -> list[Resource]:
            arn = raw["TargetGroupArn"]
            health = client.describe_target_health(TargetGroupArn=arn)["TargetHealthDescriptions"]
            merged = {**raw, "TargetHealthDescriptions": health}
            name = raw["TargetGroupName"]
            return [elb_resource(self.type_id, arn, name, merged, tags.get(arn))]

        return for_each(found, with_health)

    def detail_tables(self, res: Resource, graph: ResourceGraph) -> Sequence[DetailTable]:
        target_type = _TARGET_TYPES.get(str(res.raw.get("TargetType")))

        def label(target_id: str) -> str:
            if target_type is None:
                return target_id
            name = graph.display_name(ResourceKey(target_type, target_id))
            return target_id if name == target_id else f"{name} ({target_id})"

        rows = tuple(
            (
                label(str(item["Target"]["Id"])),
                str(item["Target"].get("Port") or ""),
                str(item["Target"].get("AvailabilityZone") or ""),
                _state(item),
                str(
                    item["TargetHealth"].get("Description")
                    or item["TargetHealth"].get("Reason")
                    or ""
                ),
            )
            for item in _targets(res)
        )
        headers = ("col.target", "col.port", "col.az", "col.health", "col.reason")
        return (DetailTable("detail.targets", headers, rows),)
