"""ec2.subnet (docs/specs/08-resource-catalog.md §3.1)."""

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
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.ec2.common import ec2_resource, paginate


def effective_route_table(res: Resource, graph: ResourceGraph) -> list[str]:
    """The route table in effect: an explicit association, else the VPC's main table."""
    subnet_id = res.key.id
    vpc_id = res.raw.get("VpcId")
    main: list[str] = []
    for table in graph.resources("ec2.route-table"):
        for association in table.raw.get("Associations") or []:
            if association.get("SubnetId") == subnet_id:
                return [table.key.id]
            if association.get("Main") and table.raw.get("VpcId") == vpc_id:
                main = [table.key.id]
    return main


@register
class SubnetAdapter(ResourceAdapter):
    type_id = "ec2.subnet"
    service = "ec2"
    title = "view.ec2.subnet"
    category = "nav.network"
    columns = (
        name_column(),
        id_column("col.subnet_id"),
        ref_column("vpc", "col.vpc", "vpc"),
        ColumnDef("cidr", "col.cidr", "CidrBlock", priority=80, min_width=18, max_width=18),
        ColumnDef(
            "az",
            "col.az",
            "AvailabilityZone",
            priority=70,
            min_width=6,
            max_width=16,
            truncate="start",  # zones of a region differ in their last character
        ),
        ColumnDef(
            "free_ips",
            "col.free_ips",
            "AvailableIpAddressCount",
            kind="number",
            min_width=4,
            max_width=8,
        ),
        ref_column("route_table", "col.route_table", "route_table", priority=45),
        ColumnDef(
            "auto_public_ip",
            "col.auto_public_ip",
            "MapPublicIpOnLaunch",
            kind="bool",
            default=False,
        ),
        ColumnDef("az_id", "col.az_id", "AvailabilityZoneId", default=False),
        ColumnDef("state", "col.state", "State", kind="state", default=False),
        tags_column(),
    )
    relations = (
        RelationDef("vpc", "ec2.vpc", "VpcId", reverse="subnets"),
        RelationDef("route_table", "ec2.route-table", effective_route_table, reverse="subnets"),
    )

    def fetch(self, ctx: FetchContext) -> Iterable[Resource]:
        for raw in paginate(ctx, "describe_subnets", "Subnets"):
            yield ec2_resource(ctx, self.type_id, "SubnetId", raw)
