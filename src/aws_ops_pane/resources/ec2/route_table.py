"""ec2.route-table (docs/specs/08-resource-catalog.md §3.1)."""

from aws_ops_pane.core.adapter import (
    ColumnDef,
    RelationDef,
    count_column,
    id_column,
    name_column,
    ref_column,
    tags_column,
)
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.ec2.common import Ec2Adapter
from aws_ops_pane.resources.ec2.routes import (
    DESTINATION_FIELDS,
    TARGET_FIELDS,
    RouteTableMutator,
    first,
)


def _is_main(res: Resource, _graph: ResourceGraph) -> bool:
    return any(a.get("Main") for a in res.raw.get("Associations") or [])


def _routes(res: Resource, _graph: ResourceGraph) -> list[str]:
    """One line per route: ``destination -> target (state)``."""
    return [
        f"{first(route, DESTINATION_FIELDS)} -> {first(route, TARGET_FIELDS)}"
        f" ({route.get('State', '?')})"
        for route in res.raw.get("Routes") or []
    ]


def _gateways(prefix: str) -> str:
    """JMESPath of the route targets of one kind: several share the field ``GatewayId``."""
    return f"Routes[?starts_with(GatewayId || '', '{prefix}')].GatewayId"


@register
class RouteTableAdapter(Ec2Adapter):
    type_id = "ec2.route-table"
    operation = "describe_route_tables"
    result_key = "RouteTables"
    id_field = "RouteTableId"
    id_filter = "route-table-id"
    mutator = RouteTableMutator()
    set_like_paths = ("Associations", "PropagatingVgws", "Routes")
    title = "view.ec2.route-table"
    category = "nav.network"
    columns = (
        name_column(),
        id_column("col.route_table_id"),
        ref_column("vpc", "col.vpc", "vpc"),
        ColumnDef("main", "col.main", _is_main, kind="bool", min_width=3, max_width=5),
        count_column("subnet_count", "col.subnet_count", "subnets", counted="ec2.subnet"),
        ColumnDef(
            "route_count",
            "col.route_count",
            "length(Routes || `[]`)",
            kind="number",
            min_width=4,
            max_width=8,
        ),
        ColumnDef("routes", "col.routes", _routes, default=False, max_width=60),
        ColumnDef("owner", "col.owner", "OwnerId", default=False, max_width=12),
        tags_column(),
    )
    relations = (
        RelationDef("vpc", "ec2.vpc", "VpcId", reverse="route_tables"),
        RelationDef(
            "route_instances", "ec2.instance", "Routes[].InstanceId", reverse="route_tables"
        ),
        RelationDef(
            "route_enis",
            "ec2.network-interface",
            "Routes[].NetworkInterfaceId",
            reverse="route_tables",
        ),
        RelationDef(
            "route_internet_gateways",
            "ec2.internet-gateway",
            _gateways("igw-"),
            reverse="route_tables",
        ),
        RelationDef(
            "route_nat_gateways",
            "ec2.nat-gateway",
            "Routes[].NatGatewayId",
            reverse="route_tables",
        ),
        # The same name as the reverse of the endpoint's own list of route tables.
        RelationDef("vpc_endpoints", "ec2.vpc-endpoint", _gateways("vpce-"), "route_tables"),
        RelationDef(
            "route_transit_gateways",
            "ec2.transit-gateway",
            "Routes[].TransitGatewayId",
            reverse="route_tables",
        ),
    )
