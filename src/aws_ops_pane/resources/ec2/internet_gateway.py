"""ec2.internet-gateway (docs/specs/08-resource-catalog.md §3.1)."""

from aws_ops_pane.core.adapter import (
    ColumnDef,
    RelationDef,
    id_column,
    name_column,
    ref_column,
    tags_column,
)
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.ec2.common import Ec2Adapter


@register
class InternetGatewayAdapter(Ec2Adapter):
    type_id = "ec2.internet-gateway"
    operation = "describe_internet_gateways"
    result_key = "InternetGateways"
    id_field = "InternetGatewayId"
    id_filter = "internet-gateway-id"
    set_like_paths = ("Attachments",)
    title = "view.ec2.internet-gateway"
    category = "nav.network"
    columns = (
        name_column(),
        id_column("col.internet_gateway_id"),
        ref_column("vpc", "col.vpc", "vpc"),
        ColumnDef("state", "col.state", "Attachments[].State", kind="state", max_width=12),
        ColumnDef("owner", "col.owner", "OwnerId", default=False, max_width=12),
        tags_column(),
    )
    relations = (RelationDef("vpc", "ec2.vpc", "Attachments[].VpcId", reverse="internet_gateways"),)
