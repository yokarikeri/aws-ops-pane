"""autoscaling.group (docs/specs/08-resource-catalog.md §3.3)."""

from collections.abc import Collection, Iterable, Sequence
from itertools import batched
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
from aws_ops_pane.core.timefmt import now_utc
from aws_ops_pane.resources.autoscaling.tagging import GroupTagsMutator, propagated_keys

_NAMES = 50
"""Names that one describe call accepts."""
_POLICY = "MixedInstancesPolicy.LaunchTemplate"
_LAUNCH_TEMPLATES = (
    "[LaunchTemplate.LaunchTemplateId,"
    f" {_POLICY}.LaunchTemplateSpecification.LaunchTemplateId,"
    f" {_POLICY}.Overrides[].LaunchTemplateSpecification.LaunchTemplateId][]"
)


def _subnets(res: Resource, _graph: ResourceGraph) -> list[str]:
    text = res.raw.get("VPCZoneIdentifier") or ""
    return [part.strip() for part in text.split(",") if part.strip()]


def _launch_source(res: Resource, graph: ResourceGraph) -> object:
    """The launch templates, or the name of the launch configuration they replaced."""
    refs = graph.refs(res.key).get("launch_templates", ())
    names = [graph.display_name(ref.key) for ref in refs]
    return names or res.raw.get("LaunchConfigurationName")


def _size(key: str, field: str, priority: int) -> ColumnDef:
    return ColumnDef(
        key, f"col.{key}", field, kind="number", priority=priority, min_width=4, max_width=8
    )


@register
class AutoScalingGroupAdapter(ResourceAdapter):
    type_id = "autoscaling.group"
    service = "autoscaling"
    title = "view.autoscaling.group"
    category = "nav.compute"
    mutator = GroupTagsMutator()
    set_like_paths = (
        "AvailabilityZoneIds",
        "AvailabilityZones",
        "EnabledMetrics",
        "LoadBalancerNames",
        "SuspendedProcesses",
        "TargetGroupARNs",
        "TrafficSources",
    )
    volatile_paths = ("PredictedCapacity", "WarmPoolSize")
    columns = (
        name_column(),
        _size("instance_count", "length(Instances || `[]`)", 80),
        _size("desired", "DesiredCapacity", 75),
        _size("min_size", "MinSize", 70),
        _size("max_size", "MaxSize", 70),
        ColumnDef(
            "launch_template",
            "col.launch_template",
            _launch_source,
            kind="ref",
            priority=60,
            min_width=14,
            max_width=28,
            truncate="middle",
        ),
        ColumnDef("health_check_type", "col.health_check_type", "HealthCheckType", max_width=16),
        ref_column("subnets", "col.subnet", "subnets", default=False),
        ref_column("target_groups", "col.target_group", "target_groups", default=False),
        ColumnDef(
            "suspended",
            "col.suspended_processes",
            "SuspendedProcesses[].ProcessName",
            default=False,
        ),
        ColumnDef("status", "col.status", "Status", kind="state", default=False),
        ColumnDef("created_at", "col.created_at", "CreatedTime", kind="datetime", default=False),
        ColumnDef("arn", "col.arn", "AutoScalingGroupARN", default=False, max_width=80),
        tags_column(),
    )
    relations = (
        RelationDef(
            "instances", "ec2.instance", "Instances[].InstanceId", reverse="auto_scaling_groups"
        ),
        RelationDef("subnets", "ec2.subnet", _subnets, reverse="auto_scaling_groups"),
        RelationDef(
            "target_groups", "elbv2.target-group", "TargetGroupARNs", reverse="auto_scaling_groups"
        ),
        RelationDef(
            "launch_templates",
            "ec2.launch-template",
            _LAUNCH_TEMPLATES,
            reverse="auto_scaling_groups",
        ),
    )

    def fetch(self, ctx: FetchContext) -> Iterable[Resource]:
        return self._describe(ctx)

    def fetch_ids(self, ctx: FetchContext, ids: Collection[str]) -> Iterable[Resource]:
        for batch in batched(sorted(ids), _NAMES, strict=False):
            yield from self._describe(ctx, AutoScalingGroupNames=list(batch))

    def _describe(self, ctx: FetchContext, **params: Any) -> Iterable[Resource]:
        paginator = ctx.client("autoscaling").get_paginator("describe_auto_scaling_groups")
        for page in paginator.paginate(**params):
            for raw in page["AutoScalingGroups"]:
                name = str(raw["AutoScalingGroupName"])
                yield Resource(
                    key=ResourceKey(self.type_id, name),
                    raw=raw,
                    name=name,
                    arn=raw.get("AutoScalingGroupARN"),
                    tags={
                        str(tag["Key"]): str(tag.get("Value", "")) for tag in raw.get("Tags") or []
                    },
                    fetched_at=now_utc(),
                )

    def snapshot(self, res: Resource) -> dict[str, Any]:
        """Without the instances, which come and go, but with what ``tags`` cannot tell."""
        rest = {key: value for key, value in res.raw.items() if key != "Instances"}
        return {**rest, "PropagatedTagKeys": propagated_keys(res)}

    def detail_tables(self, res: Resource, graph: ResourceGraph) -> Sequence[DetailTable]:
        def label(instance_id: str) -> str:
            name = graph.display_name(ResourceKey("ec2.instance", instance_id))
            return instance_id if name == instance_id else f"{name} ({instance_id})"

        rows = tuple(
            (
                label(str(item["InstanceId"])),
                str(item.get("AvailabilityZone") or ""),
                str(item.get("LifecycleState") or ""),
                str(item.get("HealthStatus") or ""),
                str((item.get("LaunchTemplate") or {}).get("Version") or ""),
            )
            for item in res.raw.get("Instances") or []
        )
        headers = ("col.instance", "col.az", "col.lifecycle", "col.health_status", "col.version")
        return (DetailTable("detail.instances", headers, rows),)
