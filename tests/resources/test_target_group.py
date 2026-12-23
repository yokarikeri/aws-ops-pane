"""elbv2.target-group (CAT-02)."""

from typing import Any

import boto3
import pytest

from aws_ops_pane.core.graph import LoadState, ResourceGraph
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.registry import registry
from tests.helpers import make_resource
from tests.resources.helpers import cell, load, name_tag

TYPE_ID = "elbv2.target-group"
ENI = "ec2.network-interface"


def test_instance_targets(ec2: Any) -> None:  # CAT-02
    vpc = ec2.create_vpc(CidrBlock="10.0.0.0/16", TagSpecifications=name_tag("main", "vpc"))
    vpc_id = vpc["Vpc"]["VpcId"]
    subnet = ec2.create_subnet(VpcId=vpc_id, CidrBlock="10.0.1.0/24")["Subnet"]["SubnetId"]
    launched = ec2.run_instances(
        ImageId="ami-12c6146b",
        MinCount=1,
        MaxCount=1,
        SubnetId=subnet,
        TagSpecifications=name_tag("web-01", "instance"),
    )
    instance = launched["Instances"][0]["InstanceId"]
    client = boto3.client("elbv2")
    arn = client.create_target_group(
        Name="web-tg",
        Protocol="HTTP",
        Port=80,
        VpcId=vpc_id,
        HealthCheckPath="/health",
        Matcher={"HttpCode": "200"},
        Tags=[{"Key": "team", "Value": "web"}],
    )["TargetGroups"][0]["TargetGroupArn"]
    client.register_targets(TargetGroupArn=arn, Targets=[{"Id": instance, "Port": 8080}])

    graph = load()
    key = ResourceKey(TYPE_ID, arn)
    for column, expected in {
        "name": "web-tg",
        "protocol": "HTTP",
        "port": 80,
        "target_type": "instance",
        "vpc": "main",
        "health_check": "HTTP:traffic-port/health (200)",
        "tags": ["team=web"],
    }.items():
        assert cell(graph, key, column) == expected, column
    assert str(cell(graph, key, "health")).endswith(" / 1")
    target = ResourceKey("ec2.instance", instance)
    assert [ref.key for ref in graph.refs(key)["target_instances"]] == [target]
    assert [ref.key for ref in graph.refs(target)["target_groups"]] == [key]
    adapter, res = registry.get(TYPE_ID), graph.get(key)
    assert adapter is not None and res is not None
    (table,) = adapter.detail_tables(res, graph)
    assert table.rows[0][:2] == (f"web-01 ({instance})", "8080")


def _group(target_type: str, *targets: tuple[str, str]) -> Resource:
    descriptions = [
        {"Target": {"Id": rid, "Port": 80}, "TargetHealth": {"State": state, "Reason": "R"}}
        for rid, state in targets
    ]
    raw = {"TargetType": target_type, "VpcId": "vpc-1", "TargetHealthDescriptions": descriptions}
    return make_resource(TYPE_ID, "tg", raw, name="tg")


def _linked(group: Resource, *others: Resource) -> ResourceGraph:
    graph = ResourceGraph()
    for res in (group, *others):
        graph.add(res.key.type_id, [res])
    graph.link(registry.relations_for)
    return graph


def test_ip_targets_are_matched_to_network_interfaces() -> None:  # CAT-02
    def eni(rid: str, vpc: str, *addresses: str) -> Resource:
        items = [{"PrivateIpAddress": address} for address in addresses]
        return make_resource(ENI, rid, {"VpcId": vpc, "PrivateIpAddresses": items})

    group = _group("ip", ("10.0.0.5", "healthy"), ("192.168.0.9", "unhealthy"))
    graph = _linked(
        group,
        eni("eni-match", "vpc-1", "10.0.0.4", "10.0.0.5"),  # a secondary address counts
        eni("eni-other", "vpc-1", "10.0.0.6"),
        eni("eni-elsewhere", "vpc-2", "10.0.0.5"),  # same address in another VPC
    )
    assert [ref.key.id for ref in graph.refs(group.key)["target_enis"]] == ["eni-match"]
    assert "target_instances" not in graph.refs(group.key)
    assert cell(graph, group.key, "health") == "1 / 2"


def test_load_balancer_and_lambda_targets() -> None:  # CAT-02
    balancer = make_resource("elbv2.load-balancer", "arn:alb", name="inner")
    group = _group("alb", ("arn:alb", "healthy"))
    graph = _linked(group, balancer)
    assert [ref.key for ref in graph.refs(group.key)["target_load_balancers"]] == [balancer.key]
    assert [ref.key for ref in graph.refs(balancer.key)["targeted_by"]] == [group.key]

    function = _group("lambda", ("arn:fn", "unavailable"))
    assert set(_linked(function).refs(function.key)) == {"vpc"}  # no link to the function
    adapter = registry.get(TYPE_ID)
    assert adapter is not None
    (table,) = adapter.detail_tables(function, ResourceGraph())
    assert table.rows == (("arn:fn", "80", "", "unavailable", "R"),)


@pytest.mark.parametrize("operation", ["DescribeTargetGroups", "DescribeTargetHealth"])
def test_empty_and_denied(ec2: Any, deny: Any, operation: str) -> None:  # RES-07
    graph = load()
    assert graph.resources(TYPE_ID) == () and graph.status(TYPE_ID).state is LoadState.OK
    vpc_id = ec2.describe_vpcs()["Vpcs"][0]["VpcId"]
    boto3.client("elbv2").create_target_group(Name="t", Protocol="HTTP", Port=80, VpcId=vpc_id)
    deny(operation)
    assert load().status(TYPE_ID).message == f"Access denied: elasticloadbalancing:{operation}"
