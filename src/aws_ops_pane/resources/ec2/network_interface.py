"""ec2.network-interface (docs/specs/08-resource-catalog.md §3.3)."""

from typing import Any

from aws_ops_pane.core.adapter import (
    ColumnDef,
    RelationDef,
    id_column,
    name_column,
    ref_column,
    tags_column,
)
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.ec2.common import Ec2Adapter


def _attached_to(res: Resource, graph: ResourceGraph) -> str | None:
    """The instance, or the AWS service that owns the attachment (``amazon-elb``)."""
    attachment = res.raw.get("Attachment") or {}
    instance = attachment.get("InstanceId")
    if instance:
        return graph.display_name(ResourceKey("ec2.instance", str(instance)))
    return attachment.get("InstanceOwnerId")


@register
class NetworkInterfaceAdapter(Ec2Adapter):
    type_id = "ec2.network-interface"
    operation = "describe_network_interfaces"
    result_key = "NetworkInterfaces"
    id_field = "NetworkInterfaceId"
    id_filter = "network-interface-id"
    tags_field = "TagSet"  # unlike the other EC2 describe calls
    set_like_paths = ("Groups", "Ipv6Addresses", "PrivateIpAddresses")
    title = "view.ec2.network-interface"
    category = "nav.network"
    columns = (
        name_column(),
        id_column("col.eni_id"),
        ColumnDef("status", "col.status", "Status", kind="state", priority=65, max_width=14),
        ColumnDef("type", "col.kind", "InterfaceType", priority=40, min_width=9, max_width=24),
        ColumnDef("private_ip", "col.private_ip", "PrivateIpAddress", priority=80, min_width=15),
        ColumnDef("public_ip", "col.public_ip", "Association.PublicIp", priority=55, min_width=15),
        ColumnDef(
            "attached_to",
            "col.attached_to",
            _attached_to,
            kind="ref",
            priority=60,
            min_width=14,
            max_width=28,
            truncate="middle",
        ),
        ref_column("vpc", "col.vpc", "vpc", default=False),
        ref_column("subnet", "col.subnet", "subnet", default=False),
        ref_column("security_groups", "col.security_groups", "security_groups", default=False),
        ColumnDef("description", "col.description", "Description", default=False),
        ColumnDef(
            "requester_managed",
            "col.requester_managed",
            "RequesterManaged",
            kind="bool",
            default=False,
        ),
        tags_column(),
    )
    relations = (
        RelationDef("vpc", "ec2.vpc", "VpcId", reverse="network_interfaces"),
        RelationDef("subnet", "ec2.subnet", "SubnetId", reverse="network_interfaces"),
        RelationDef(
            "security_groups",
            "ec2.security-group",
            "Groups[].GroupId",
            reverse="network_interfaces",
        ),
        RelationDef(
            "instance", "ec2.instance", "Attachment.InstanceId", reverse="network_interfaces"
        ),
    )

    def display_name(self, raw: dict[str, Any], tagged: str | None) -> str | None:
        return tagged or raw.get("Description") or None
