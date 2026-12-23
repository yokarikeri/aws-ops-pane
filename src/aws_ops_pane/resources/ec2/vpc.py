"""ec2.vpc (docs/specs/08-resource-catalog.md §3.1)."""

from collections.abc import Iterable

from aws_ops_pane.core.adapter import (
    ColumnDef,
    FetchContext,
    ResourceAdapter,
    id_column,
    name_column,
    tags_column,
)
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.ec2.common import ec2_resource, paginate


def _extra_cidrs(res: Resource, _graph: ResourceGraph) -> list[str]:
    primary = res.raw.get("CidrBlock")
    associations = res.raw.get("CidrBlockAssociationSet") or []
    return [a["CidrBlock"] for a in associations if a.get("CidrBlock") not in (None, primary)]


@register
class VpcAdapter(ResourceAdapter):
    type_id = "ec2.vpc"
    service = "ec2"
    title = "view.ec2.vpc"
    category = "nav.network"
    columns = (
        name_column(),
        id_column("col.vpc_id"),
        ColumnDef("cidr", "col.cidr", "CidrBlock", priority=80, min_width=18, max_width=18),
        ColumnDef("state", "col.state", "State", kind="state", priority=70, max_width=12),
        ColumnDef("default", "col.default", "IsDefault", kind="bool", min_width=3, max_width=7),
        ColumnDef("extra_cidrs", "col.extra_cidrs", _extra_cidrs, default=False),
        ColumnDef("dhcp_options", "col.dhcp_options", "DhcpOptionsId", default=False),
        ColumnDef("owner", "col.owner", "OwnerId", default=False, max_width=12),
        tags_column(),
    )

    def fetch(self, ctx: FetchContext) -> Iterable[Resource]:
        for raw in paginate(ctx, "describe_vpcs", "Vpcs"):
            yield ec2_resource(ctx, self.type_id, "VpcId", raw)
