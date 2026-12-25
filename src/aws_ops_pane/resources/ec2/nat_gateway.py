"""ec2.nat-gateway (docs/specs/08-resource-catalog.md §3.1)."""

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
class NatGatewayAdapter(Ec2Adapter):
    type_id = "ec2.nat-gateway"
    operation = "describe_nat_gateways"
    result_key = "NatGateways"
    id_field = "NatGatewayId"
    id_filter = "nat-gateway-id"
    filter_param = "Filter"  # unlike the other EC2 describe calls
    set_like_paths = ("AttachedAppliances", "NatGatewayAddresses")
    title = "view.ec2.nat-gateway"
    category = "nav.network"
    columns = (
        name_column(),
        id_column("col.nat_gateway_id"),
        ColumnDef("state", "col.state", "State", kind="state", priority=75, max_width=12),
        ColumnDef("connectivity", "col.connectivity", "ConnectivityType", max_width=10),
        ColumnDef(
            "public_ip",
            "col.public_ip",
            "NatGatewayAddresses[].PublicIp",
            priority=70,
            min_width=15,
        ),
        ref_column("vpc", "col.vpc", "vpc"),
        ref_column("subnet", "col.subnet", "subnet", priority=55),
        ColumnDef("private_ip", "col.private_ip", "NatGatewayAddresses[].PrivateIp", default=False),
        ColumnDef("availability_mode", "col.availability_mode", "AvailabilityMode", default=False),
        ColumnDef("failure", "col.failure", "FailureMessage", default=False),
        ColumnDef("created_at", "col.created_at", "CreateTime", kind="datetime", default=False),
        tags_column(),
    )
    relations = (
        RelationDef("vpc", "ec2.vpc", "VpcId", reverse="nat_gateways"),
        RelationDef("subnet", "ec2.subnet", "SubnetId", reverse="nat_gateways"),
        RelationDef(
            "elastic_ips",
            "ec2.elastic-ip",
            "NatGatewayAddresses[].AllocationId",
            reverse="nat_gateways",
        ),
        RelationDef(
            "network_interfaces",
            "ec2.network-interface",
            "NatGatewayAddresses[].NetworkInterfaceId",
            reverse="nat_gateways",
        ),
    )
