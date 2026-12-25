"""ec2.transit-gateway (docs/specs/08-resource-catalog.md §3.1)."""

from aws_ops_pane.core.adapter import ColumnDef, id_column, name_column, tags_column
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.ec2.common import Ec2Adapter


@register
class TransitGatewayAdapter(Ec2Adapter):
    type_id = "ec2.transit-gateway"
    operation = "describe_transit_gateways"
    result_key = "TransitGateways"
    id_field = "TransitGatewayId"
    id_filter = "transit-gateway-id"
    set_like_paths = ("Options.TransitGatewayCidrBlocks",)
    title = "view.ec2.transit-gateway"
    category = "nav.network"
    columns = (
        name_column(),
        id_column("col.transit_gateway_id"),
        ColumnDef("state", "col.state", "State", kind="state", priority=70, max_width=12),
        ColumnDef("description", "col.description", "Description", min_width=12),
        ColumnDef("owner", "col.owner", "OwnerId", priority=60, min_width=12, max_width=12),
        ColumnDef("asn", "col.asn", "Options.AmazonSideAsn", kind="number", default=False),
        ColumnDef("cidr", "col.cidr", "Options.TransitGatewayCidrBlocks", default=False),
        ColumnDef("created_at", "col.created_at", "CreationTime", kind="datetime", default=False),
        tags_column(),
    )
