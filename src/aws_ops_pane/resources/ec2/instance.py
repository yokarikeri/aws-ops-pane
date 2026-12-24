"""ec2.instance (docs/specs/08-resource-catalog.md §3.3)."""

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
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.ec2.common import Ec2Adapter
from aws_ops_pane.resources.ec2.power import InstanceMutator


def _instance_profile(res: Resource, _graph: ResourceGraph) -> list[str]:
    """The profile name: the last part of the ARN, whatever path it has."""
    arn = (res.raw.get("IamInstanceProfile") or {}).get("Arn")
    return [str(arn).rpartition("/")[2]] if arn else []


@register
class InstanceAdapter(Ec2Adapter):
    type_id = "ec2.instance"
    operation = "describe_instances"
    result_key = "Reservations"
    id_field = "InstanceId"
    id_filter = "instance-id"
    mutator = InstanceMutator()
    set_like_paths = (
        "BlockDeviceMappings",
        "NetworkInterfaces",
        "NetworkInterfaces[].Groups",
        "NetworkInterfaces[].Ipv6Addresses",
        "NetworkInterfaces[].PrivateIpAddresses",
        "ProductCodes",
        "SecurityGroups",
    )
    title = "view.ec2.instance"
    category = "nav.compute"
    columns = (
        name_column(),
        id_column("col.instance_id"),
        ColumnDef(
            "state",
            "col.state",
            "State.Name",
            kind="state",
            priority=80,
            min_width=13,
            max_width=13,
        ),
        ColumnDef("type", "col.type", "InstanceType", priority=60, min_width=12, max_width=18),
        ColumnDef(
            "az",
            "col.az",
            "Placement.AvailabilityZone",
            priority=50,
            max_width=16,
            truncate="start",
        ),
        ColumnDef("private_ip", "col.private_ip", "PrivateIpAddress", priority=70, min_width=15),
        ColumnDef("public_ip", "col.public_ip", "PublicIpAddress", priority=55, min_width=15),
        ref_column("vpc", "col.vpc", "vpc", default=False),
        ref_column("subnet", "col.subnet", "subnet", default=False),
        ref_column("security_groups", "col.security_groups", "security_groups", default=False),
        ref_column("instance_profile", "col.instance_profile", "instance_profile", default=False),
        ref_column("image", "col.image", "image", default=False),
        ColumnDef("key_pair", "col.key_pair", "KeyName", default=False),
        ColumnDef("launched_at", "col.launched_at", "LaunchTime", kind="datetime", default=False),
        ColumnDef("platform", "col.platform", "PlatformDetails", default=False),
        ColumnDef("architecture", "col.architecture", "Architecture", default=False),
        tags_column(),
    )
    relations = (
        RelationDef("vpc", "ec2.vpc", "VpcId", reverse="instances"),
        RelationDef("subnet", "ec2.subnet", "SubnetId", reverse="instances"),
        RelationDef(
            "security_groups",
            "ec2.security-group",
            "SecurityGroups[].GroupId",
            reverse="instances",
        ),
        RelationDef(
            "network_interfaces",
            "ec2.network-interface",
            "NetworkInterfaces[].NetworkInterfaceId",
            reverse="instance",
        ),
        RelationDef(
            "volumes", "ec2.volume", "BlockDeviceMappings[].Ebs.VolumeId", reverse="instance"
        ),
        RelationDef("image", "ec2.image", "ImageId", reverse="instances"),
        RelationDef(
            "instance_profile", "iam.instance-profile", _instance_profile, reverse="instances"
        ),
    )

    def items(self, ctx: FetchContext, **params: Any) -> Iterator[dict[str, Any]]:
        for reservation in super().items(ctx, **params):
            yield from reservation.get("Instances", [])
