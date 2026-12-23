"""ec2.volume (docs/specs/08-resource-catalog.md §3.3)."""

from collections.abc import Iterable

from aws_ops_pane.core.adapter import (
    ColumnDef,
    FetchContext,
    RelationDef,
    ResourceAdapter,
    id_column,
    name_column,
    ref_column,
    tags_column,
)
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.ec2.common import ec2_resource, paginate


@register
class VolumeAdapter(ResourceAdapter):
    type_id = "ec2.volume"
    service = "ec2"
    title = "view.ec2.volume"
    category = "nav.compute"
    columns = (
        name_column(),
        id_column("col.volume_id"),
        ColumnDef("state", "col.state", "State", kind="state", priority=70, max_width=12),
        ColumnDef("size", "col.size_gib", "Size", kind="number", priority=65, max_width=10),
        ColumnDef("type", "col.type", "VolumeType", max_width=10),
        ref_column("instance", "col.attached_to", "instance"),
        ColumnDef("az", "col.az", "AvailabilityZone", priority=45, max_width=16, truncate="start"),
        ColumnDef("iops", "col.iops", "Iops", kind="number", default=False),
        ColumnDef("throughput", "col.throughput", "Throughput", kind="number", default=False),
        ColumnDef("encrypted", "col.encrypted", "Encrypted", kind="bool", default=False),
        ColumnDef("created_at", "col.created_at", "CreateTime", kind="datetime", default=False),
        tags_column(),
    )
    relations = (
        RelationDef("instance", "ec2.instance", "Attachments[].InstanceId", reverse="volumes"),
    )

    def fetch(self, ctx: FetchContext) -> Iterable[Resource]:
        for raw in paginate(ctx, "describe_volumes", "Volumes"):
            yield ec2_resource(ctx, self.type_id, "VolumeId", raw)
