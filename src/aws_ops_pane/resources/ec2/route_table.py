"""ec2.route-table (docs/specs/08-resource-catalog.md §3.1)."""

from collections.abc import Iterable
from typing import Any

from aws_ops_pane.core.adapter import (
    ColumnDef,
    FetchContext,
    RelationDef,
    ResourceAdapter,
    count_column,
    id_column,
    name_column,
    ref_column,
    tags_column,
)
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.ec2.common import ec2_resource, paginate

_DESTINATION_FIELDS = (
    "DestinationCidrBlock",
    "DestinationIpv6CidrBlock",
    "DestinationPrefixListId",
)
_TARGET_FIELDS = (
    "GatewayId",
    "NatGatewayId",
    "TransitGatewayId",
    "VpcPeeringConnectionId",
    "NetworkInterfaceId",
    "InstanceId",
    "EgressOnlyInternetGatewayId",
    "LocalGatewayId",
    "CarrierGatewayId",
    "CoreNetworkArn",
)


def _first(route: dict[str, Any], fields: tuple[str, ...]) -> str:
    return next((str(route[field]) for field in fields if route.get(field)), "?")


def _is_main(res: Resource, _graph: ResourceGraph) -> bool:
    return any(a.get("Main") for a in res.raw.get("Associations") or [])


def _routes(res: Resource, _graph: ResourceGraph) -> list[str]:
    """One line per route: ``destination -> target (state)``."""
    return [
        f"{_first(route, _DESTINATION_FIELDS)} -> {_first(route, _TARGET_FIELDS)}"
        f" ({route.get('State', '?')})"
        for route in res.raw.get("Routes") or []
    ]


@register
class RouteTableAdapter(ResourceAdapter):
    type_id = "ec2.route-table"
    service = "ec2"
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
    )

    def fetch(self, ctx: FetchContext) -> Iterable[Resource]:
        for raw in paginate(ctx, "describe_route_tables", "RouteTables"):
            yield ec2_resource(ctx, self.type_id, "RouteTableId", raw)
