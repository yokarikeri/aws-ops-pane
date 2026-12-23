"""Instances, network interfaces, Elastic IPs and volumes against moto (CAT-03)."""

from datetime import datetime
from typing import Any

import pytest

from aws_ops_pane.core.graph import LoadState, ResourceGraph
from aws_ops_pane.core.model import ResourceKey
from aws_ops_pane.core.registry import registry
from tests.conftest import TEST_REGION
from tests.helpers import make_resource
from tests.resources.helpers import cell, load, name_tag

TYPES = {
    "ec2.network-interface": "DescribeNetworkInterfaces",
    "ec2.elastic-ip": "DescribeAddresses",
    "ec2.instance": "DescribeInstances",
    "ec2.volume": "DescribeVolumes",
}
IMAGE = "ami-12c6146b"  # one of the images moto starts with


def _targets(graph: ResourceGraph, key: ResourceKey, relation: str) -> list[str]:
    return [ref.key.id for ref in graph.refs(key).get(relation, ())]


def test_instance_and_everything_around_it(ec2: Any) -> None:  # CAT-03
    vpc = ec2.create_vpc(CidrBlock="10.0.0.0/16", TagSpecifications=name_tag("main", "vpc"))
    vpc_id = vpc["Vpc"]["VpcId"]
    zone = f"{TEST_REGION}a"
    subnet = ec2.create_subnet(
        VpcId=vpc_id,
        CidrBlock="10.0.1.0/24",
        AvailabilityZone=zone,
        TagSpecifications=name_tag("private-a", "subnet"),
    )["Subnet"]["SubnetId"]
    group = ec2.create_security_group(GroupName="web", Description="web", VpcId=vpc_id)["GroupId"]
    unused = ec2.create_security_group(GroupName="old", Description="old", VpcId=vpc_id)["GroupId"]
    raw = ec2.run_instances(
        ImageId=IMAGE,
        InstanceType="t3.micro",
        MinCount=1,
        MaxCount=1,
        SubnetId=subnet,
        SecurityGroupIds=[group],
        TagSpecifications=name_tag("web-01", "instance"),
    )["Instances"][0]
    instance = ResourceKey("ec2.instance", raw["InstanceId"])
    data = ec2.create_volume(
        AvailabilityZone=zone,
        Size=20,
        VolumeType="gp3",
        TagSpecifications=name_tag("data", "volume"),
    )["VolumeId"]
    ec2.attach_volume(VolumeId=data, InstanceId=instance.id, Device="/dev/sdf")
    address = ec2.allocate_address(Domain="vpc")
    ec2.associate_address(AllocationId=address["AllocationId"], InstanceId=instance.id)

    graph = load()
    assert all(graph.status(type_id).state is LoadState.OK for type_id in TYPES)

    for column, expected in {
        "name": "web-01",
        "state": "running",
        "type": "t3.micro",
        "az": zone,
        "public_ip": address["PublicIp"],
        "vpc": "main",
        "subnet": "private-a",
        "security_groups": "web",
        "image": IMAGE,
    }.items():
        assert cell(graph, instance, column) == expected, column
    assert str(cell(graph, instance, "private_ip")).startswith("10.0.1.")
    assert isinstance(cell(graph, instance, "launched_at"), datetime)
    (image,) = graph.refs(instance)["image"]
    assert image.resolved is False  # AMIs are not loaded yet; the reference is kept (RES-05)

    # both ends name each other, yet every target is listed once
    enis = _targets(graph, instance, "network_interfaces")
    volumes = _targets(graph, instance, "volumes")
    assert len(enis) == 1
    assert data in volumes and len(volumes) == len(set(volumes)) == 2  # root and data

    eni = ResourceKey("ec2.network-interface", enis[0])
    assert _targets(graph, eni, "instance") == [instance.id]
    assert cell(graph, eni, "attached_to") == "web-01"
    assert cell(graph, eni, "status") == "in-use"
    assert cell(graph, eni, "subnet") == "private-a"

    volume = ResourceKey("ec2.volume", data)
    assert cell(graph, volume, "name") == "data"
    assert cell(graph, volume, "size") == 20
    assert cell(graph, volume, "type") == "gp3"
    assert cell(graph, volume, "instance") == "web-01"
    assert _targets(graph, volume, "instance") == [instance.id]

    eip = ResourceKey("ec2.elastic-ip", address["AllocationId"])
    assert cell(graph, eip, "name") == address["PublicIp"]  # no Name tag
    assert cell(graph, eip, "instance") == "web-01"
    assert _targets(graph, instance, "elastic_ips") == [eip.id]

    web, old = (ResourceKey("ec2.security-group", rid) for rid in (group, unused))
    assert _targets(graph, web, "instances") == [instance.id]
    assert cell(graph, web, "eni_count") == 1
    assert cell(graph, old, "eni_count") == 0
    assert _targets(graph, ResourceKey("ec2.subnet", subnet), "instances") == [instance.id]


def test_network_interface_names_tags_and_owners(ec2: Any) -> None:  # CAT-03
    def eni(rid: str, raw: dict[str, Any]) -> ResourceKey:
        graph.add("ec2.network-interface", [make_resource("ec2.network-interface", rid, raw)])
        return ResourceKey("ec2.network-interface", rid)

    vpc = ec2.create_vpc(CidrBlock="10.0.0.0/16")["Vpc"]["VpcId"]
    subnet = ec2.create_subnet(VpcId=vpc, CidrBlock="10.0.1.0/24")["Subnet"]["SubnetId"]
    described, tagged = (
        ec2.create_network_interface(SubnetId=subnet, Description="spare")["NetworkInterface"][
            "NetworkInterfaceId"
        ]
        for _ in range(2)
    )
    ec2.create_tags(Resources=[tagged], Tags=[{"Key": "Name", "Value": "db"}])
    graph = load()
    assert cell(graph, ResourceKey("ec2.network-interface", described), "name") == "spare"
    assert cell(graph, ResourceKey("ec2.network-interface", tagged), "name") == "db"
    assert cell(graph, ResourceKey("ec2.network-interface", tagged), "attached_to") is None

    service = eni("eni-elb", {"Attachment": {"InstanceOwnerId": "amazon-elb"}})
    assert cell(graph, service, "attached_to") == "amazon-elb"
    gone = eni("eni-gone", {"Attachment": {"InstanceId": "i-gone", "InstanceOwnerId": "1"}})
    assert cell(graph, gone, "attached_to") == "i-gone"


def test_instance_profile_is_matched_by_name() -> None:  # CAT-03
    adapter = registry.get("ec2.instance")
    assert adapter is not None
    relation = next(item for item in adapter.relations if item.name == "instance_profile")
    arn = "arn:aws:iam::123456789012:instance-profile/team/web"
    with_profile = make_resource("ec2.instance", "i-1", {"IamInstanceProfile": {"Arn": arn}})
    assert relation.target_ids(with_profile, ResourceGraph()) == ["web"]
    assert relation.target_ids(make_resource("ec2.instance", "i-2"), ResourceGraph()) == []


@pytest.mark.usefixtures("ec2")
def test_nothing_there() -> None:  # CAT-03
    graph = load()
    for type_id in TYPES:
        assert graph.resources(type_id) == ()
        assert graph.status(type_id).state is LoadState.OK


@pytest.mark.parametrize(("type_id", "operation"), TYPES.items())
@pytest.mark.usefixtures("ec2")
def test_denied(deny: Any, type_id: str, operation: str) -> None:  # RES-07
    deny(operation)
    graph = load()
    assert graph.status(type_id).state is LoadState.DENIED
    assert graph.status(type_id).message == f"Access denied: ec2:{operation}"
    assert graph.status("ec2.vpc").state is LoadState.OK
    group = graph.resources("ec2.security-group")[0].key
    expected = None if type_id == "ec2.network-interface" else 0
    assert cell(graph, group, "eni_count") == expected  # unknown is not "unused"
