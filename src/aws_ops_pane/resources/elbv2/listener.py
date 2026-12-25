"""elbv2.listener (docs/specs/08-resource-catalog.md §3.2)."""

from collections.abc import Collection, Iterable
from typing import Any

from aws_ops_pane.core.adapter import (
    ColumnDef,
    FetchContext,
    RelationDef,
    ResourceAdapter,
    ref_column,
    tags_column,
)
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.elbv2.common import (
    LISTENER,
    LOAD_BALANCER,
    TARGET_GROUP,
    actions_text,
    elb_resource,
    for_each,
    forwarded_to,
    paginate,
    tagged,
)
from aws_ops_pane.resources.elbv2.tagging import ElbTagsMutator


def _name(raw: dict[str, Any]) -> str:
    """``HTTPS:443``. The listener of a gateway load balancer has neither part."""
    protocol, port = raw.get("Protocol"), raw.get("Port")
    return f"{protocol}:{port}" if protocol and port else "all"


@register
class ListenerAdapter(ResourceAdapter):
    type_id = LISTENER
    service = "elbv2"
    title = "view.elbv2.listener"
    category = "nav.load_balancing"
    mutator = ElbTagsMutator()
    depends_on = (LOAD_BALANCER,)
    columns = (
        ref_column("load_balancer", "col.load_balancer", "load_balancer", priority=100),
        ColumnDef("protocol", "col.protocol", "Protocol", priority=80, max_width=8),
        ColumnDef("port", "col.port", "Port", kind="number", priority=85, max_width=6),
        ColumnDef(
            "default_action",
            "col.default_action",
            lambda res, graph: actions_text(res.raw.get("DefaultActions"), graph),
            min_width=20,
            max_width=60,
        ),
        ColumnDef("ssl_policy", "col.ssl_policy", "SslPolicy", default=False),
        ref_column("certificates", "col.certificates", "certificates", default=False, max_width=80),
        ColumnDef("arn", "col.arn", "ListenerArn", default=False, max_width=80),
        tags_column(),
    )
    relations = (
        RelationDef("load_balancer", LOAD_BALANCER, "LoadBalancerArn", reverse="listeners"),
        RelationDef(
            "target_groups",
            TARGET_GROUP,
            lambda res, _graph: forwarded_to(res.raw.get("DefaultActions")),
            reverse="listeners",
        ),
        RelationDef(
            "certificates",
            "acm.certificate",
            "Certificates[].CertificateArn",
            reverse="listeners",
        ),
    )

    set_like_paths = ("Certificates", "DefaultActions[].ForwardConfig.TargetGroups")

    def fetch(self, ctx: FetchContext) -> Iterable[Resource]:
        found = for_each(
            ctx.loaded(LOAD_BALANCER),
            lambda balancer: self._describe(ctx, LoadBalancerArn=balancer.key.id),
        )
        return self._resources(ctx, found)

    def fetch_ids(self, ctx: FetchContext, ids: Collection[str]) -> Iterable[Resource]:
        found = for_each(sorted(ids), lambda arn: self._describe(ctx, ListenerArns=[arn]))
        return self._resources(ctx, found)

    def _describe(self, ctx: FetchContext, **params: Any) -> list[Any]:
        return list(paginate(ctx, "describe_listeners", "Listeners", **params))

    def _resources(self, ctx: FetchContext, found: list[Any]) -> list[Resource]:
        return [
            elb_resource(self.type_id, raw["ListenerArn"], _name(raw), raw, tags)
            for raw, tags in tagged(ctx, "ListenerArn", found)
        ]
