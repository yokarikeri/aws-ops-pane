"""ec2.elastic-ip (docs/specs/08-resource-catalog.md §3.3)."""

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
from aws_ops_pane.resources.ec2.common import ec2_resource


@register
class ElasticIpAdapter(ResourceAdapter):
    type_id = "ec2.elastic-ip"
    service = "ec2"
    title = "view.ec2.elastic-ip"
    category = "nav.network"
    columns = (
        name_column(),
        ColumnDef("public_ip", "col.public_ip", "PublicIp", priority=80, min_width=15),
        id_column("col.allocation_id", max_width=26),
        ref_column("instance", "col.instance", "instance"),
        ref_column("network_interface", "col.network_interface", "network_interface", priority=45),
        ColumnDef("private_ip", "col.private_ip", "PrivateIpAddress", priority=50, min_width=15),
        ColumnDef("association_id", "col.association_id", "AssociationId", default=False),
        ColumnDef("border_group", "col.border_group", "NetworkBorderGroup", default=False),
        tags_column(),
    )
    relations = (
        RelationDef("instance", "ec2.instance", "InstanceId", reverse="elastic_ips"),
        RelationDef(
            "network_interface",
            "ec2.network-interface",
            "NetworkInterfaceId",
            reverse="elastic_ips",
        ),
    )

    def fetch(self, ctx: FetchContext) -> Iterable[Resource]:
        # DescribeAddresses has no pagination: one call returns every address.
        for raw in ctx.client("ec2").describe_addresses().get("Addresses", []):
            res = ec2_resource(ctx, self.type_id, "AllocationId", raw)
            res.name = res.name or raw.get("PublicIp")
            yield res
