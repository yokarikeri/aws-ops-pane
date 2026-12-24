"""ec2.elastic-ip (docs/specs/08-resource-catalog.md §3.3)."""

from collections.abc import Iterator
from typing import Any

from aws_ops_pane.core.adapter import (
    ColumnDef,
    FetchContext,
    RelationDef,
    id_column,
    name_column,
    ref_column,
    tags_column,
)
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.ec2.association import ElasticIpMutator
from aws_ops_pane.resources.ec2.common import Ec2Adapter


@register
class ElasticIpAdapter(Ec2Adapter):
    type_id = "ec2.elastic-ip"
    operation = "describe_addresses"
    result_key = "Addresses"
    id_field = "AllocationId"
    id_filter = "allocation-id"
    mutator = ElasticIpMutator()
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

    def items(self, ctx: FetchContext, **params: Any) -> Iterator[dict[str, Any]]:
        # DescribeAddresses has no pagination: one call returns every address.
        yield from ctx.client("ec2").describe_addresses(**params).get("Addresses", [])

    def display_name(self, raw: dict[str, Any], tagged: str | None) -> str | None:
        return tagged or raw.get("PublicIp")
