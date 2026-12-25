"""The plans of the mutators against AWS Emulator (DEV-07). Run with ``mise run test:emulator``.

Only operations judged to work are called (docs/specs/09-dev-environment.md §3.6). That
leaves out DryRun, so gate 2 is not involved, and removing egress rules.
"""

from collections.abc import Callable
from typing import Any

import pytest
from botocore import xform_name

from aws_ops_pane import resources  # noqa: F401  (registers the adapters)
from aws_ops_pane.aws.fetcher import fetch_current
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.mutator import Operation
from aws_ops_pane.core.registry import registry
from tests.emulator.conftest import Connection

pytestmark = pytest.mark.emulator

VERIFIED = {
    "CreateTags",
    "DeleteTags",
    "AuthorizeSecurityGroupIngress",
    "AuthorizeSecurityGroupEgress",
    "RevokeSecurityGroupIngress",
    "UpdateSecurityGroupRuleDescriptionsIngress",
    "UpdateSecurityGroupRuleDescriptionsEgress",
    "AddTags",
    "RemoveTags",
    "RegisterTargets",
    "DeregisterTargets",
    "TagRole",
    "UntagRole",
    "CreateSecurityGroup",
    "DeleteSecurityGroup",
    "CreateRoute",
    "ReplaceRoute",
    "DeleteRoute",
    "AssociateAddress",
    "DisassociateAddress",
    "CreateRule",
    "ModifyRule",
    "DeleteRule",
    "SetRulePriorities",
    "CreateOrUpdateTags",
    "AddTagsToCertificate",
}

type Change = Callable[[ResourceKey, dict[str, Any]], list[str]]


@pytest.fixture(scope="module")
def vpc(connection: Connection) -> str:
    created = connection[0].client("ec2").create_vpc(CidrBlock="10.50.0.0/16")
    return str(created["Vpc"]["VpcId"])


@pytest.fixture
def change(connection: Connection) -> Change:
    """Apply new spec fields, and return the APIs that were called."""

    def apply(key: ResourceKey, fields: dict[str, Any]) -> list[str]:
        clients, _ = connection
        adapter = registry.get(key.type_id)
        assert adapter is not None and adapter.mutator is not None
        mutator, graph = adapter.mutator, ResourceGraph()
        current = fetch_current(registry, *connection, [key])[key]
        old = mutator.to_spec(current, graph)
        written = mutator.spec_model.model_validate({**old.model_dump(), **fields})
        new = mutator.resolve(current, written, graph)
        issues = mutator.validate(old, new, graph)
        assert not [issue for issue in issues if issue.severity == "error"]
        operations = mutator.plan("update", current, old, new).operations
        for operation in operations:
            assert operation.api in VERIFIED
            client = clients.client(operation.service)
            getattr(client, xform_name(operation.api))(**operation.params)
        after = fetch_current(registry, *connection, [key])[key]
        assert mutator.reached(new, mutator.to_spec(after, graph))
        again = mutator.resolve(after, new, graph)
        assert mutator.plan("update", after, mutator.to_spec(after, graph), again).operations == ()
        return [operation.api for operation in operations]

    return apply


def rule(protocol: str, ports: str, peer: dict[str, str], description: str) -> dict[str, str]:
    return {"protocol": protocol, "ports": ports, "description": description, **peer}


def test_security_group_rules(connection: Connection, vpc: str, change: Change) -> None:
    ec2 = connection[0].client("ec2")
    group = ec2.create_security_group(GroupName="edit", Description="edit", VpcId=vpc)["GroupId"]
    key = ResourceKey("ec2.security-group", group)
    everything = {"protocol": "all", "ports": "all", "destination": "0.0.0.0/0"}
    https = rule("tcp", "443", {"source": "198.51.100.0/24"}, "office")
    ipv6 = rule("udp", "5000-5010", {"source": "2001:db8:61::/48"}, "v6")
    members = rule("tcp", "8080", {"source": group}, "members")
    dns = rule("udp", "53", {"destination": "203.0.113.0/24"}, "dns")

    added = change(key, {"ingress": [https, ipv6, members], "egress": [everything, dns]})
    assert added == ["AuthorizeSecurityGroupIngress", "AuthorizeSecurityGroupEgress"]
    edited = {
        "ingress": [{**https, "description": "head office"}, members],
        "egress": [everything, {**dns, "description": "resolver"}],
        "tags": {"team": "web"},
    }
    assert change(key, edited) == [
        "UpdateSecurityGroupRuleDescriptionsIngress",
        "UpdateSecurityGroupRuleDescriptionsEgress",
        "RevokeSecurityGroupIngress",
        "CreateTags",
    ]
    assert change(key, {"tags": {}}) == ["DeleteTags"]


def test_scaling_group_tags(connection: Connection, vpc: str, change: Change) -> None:
    ec2, autoscaling = (connection[0].client(name) for name in ("ec2", "autoscaling"))
    subnet = ec2.create_subnet(VpcId=vpc, CidrBlock="10.50.200.0/24")["Subnet"]["SubnetId"]
    images = ec2.describe_images(
        Owners=["amazon"], Filters=[{"Name": "name", "Values": ["al2023-ami-*-x86_64"]}]
    )["Images"]
    template = ec2.create_launch_template(
        LaunchTemplateName="edit",
        LaunchTemplateData={"InstanceType": "t3.micro", "ImageId": images[0]["ImageId"]},
    )["LaunchTemplate"]["LaunchTemplateId"]
    autoscaling.create_auto_scaling_group(
        AutoScalingGroupName="edit",
        MinSize=0,
        MaxSize=0,
        LaunchTemplate={"LaunchTemplateId": template},
        VPCZoneIdentifier=subnet,
        Tags=[{"Key": "team", "Value": "web", "PropagateAtLaunch": True}],
    )
    key = ResourceKey("autoscaling.group", "edit")
    assert change(key, {"tags": {"team": "api", "cost": "1"}}) == ["CreateOrUpdateTags"]
    groups = autoscaling.describe_auto_scaling_groups(AutoScalingGroupNames=["edit"])
    tags = groups["AutoScalingGroups"][0]["Tags"]
    assert {tag["Key"]: tag["PropagateAtLaunch"] for tag in tags} == {"team": True, "cost": False}
    assert change(key, {"tags": {"cost": "1"}}) == ["DeleteTags"]


def test_certificate_tags(connection: Connection, change: Change) -> None:
    acm = connection[0].client("acm")
    arn = acm.request_certificate(DomainName="edit.example.com", ValidationMethod="DNS")
    key = ResourceKey("acm.certificate", arn["CertificateArn"])
    assert change(key, {"tags": {"team": "web"}}) == ["AddTagsToCertificate"]


def test_targets_and_tags(connection: Connection, vpc: str, change: Change) -> None:
    connection[0].client("ec2").create_subnet(VpcId=vpc, CidrBlock="10.50.0.0/24")
    elbv2 = connection[0].client("elbv2")
    group = elbv2.create_target_group(
        Name="edit", Protocol="HTTP", Port=80, VpcId=vpc, TargetType="ip"
    )["TargetGroups"][0]
    key = ResourceKey("elbv2.target-group", group["TargetGroupArn"])
    first, second = {"id": "10.50.0.10", "port": "80"}, {"id": "10.50.0.11", "port": "80"}
    assert change(key, {"targets": [first], "tags": {"team": "web"}}) == [
        "RegisterTargets",
        "AddTags",
    ]
    assert change(key, {"targets": [second], "tags": {}}) == [
        "RegisterTargets",
        "DeregisterTargets",
        "RemoveTags",
    ]


def test_role_tags(connection: Connection, change: Change) -> None:
    iam = connection[0].client("iam")
    trust = '{"Version":"2012-10-17","Statement":[{"Effect":"Allow",'
    trust += '"Principal":{"Service":"ec2.amazonaws.com"},"Action":"sts:AssumeRole"}]}'
    iam.create_role(RoleName="edit", AssumeRolePolicyDocument=trust)
    key = ResourceKey("iam.role", "edit")
    assert change(key, {"tags": {"team": "web", "env": "dev"}}) == ["TagRole"]
    assert change(key, {"tags": {"team": "ops"}}) == ["TagRole", "UntagRole"]


def run(connection: Connection, operations: tuple[Operation, ...]) -> tuple[list[str], str]:
    """Call them in order. Returns the APIs and the id of what they created."""
    created = ""
    for operation in operations:
        assert operation.api in VERIFIED
        ready = operation.with_id(created)
        client = connection[0].client(operation.service)
        response = getattr(client, xform_name(operation.api))(**ready.params)
        created = operation.created_id(response) or created
    return [operation.api for operation in operations], created


def create_and_delete(
    connection: Connection, type_id: str, graph: ResourceGraph, fields: dict[str, Any]
) -> tuple[ResourceKey, list[str], Callable[[], list[str]]]:
    """Create one from the template. The last value deletes it again."""
    adapter = registry.get(type_id)
    assert adapter is not None and adapter.mutator is not None
    mutator = adapter.mutator
    blank = mutator.blank(None, graph)
    new = mutator.spec_model.model_validate({**blank.model_dump(exclude_none=True), **fields})
    new = mutator.resolve(None, new, graph)
    issues = mutator.validate(blank, new, graph)
    assert not [issue for issue in issues if issue.severity == "error"]
    apis, created = run(connection, mutator.plan_create(new).operations)
    key = ResourceKey(type_id, created)

    def current() -> Resource | None:
        return fetch_current(registry, *connection, [key]).get(key)

    found = current()
    assert found is not None and mutator.reached(new, mutator.to_spec(found, graph))

    def delete() -> list[str]:
        res = current()
        assert res is not None
        spec = mutator.to_spec(res, graph)
        apis, _ = run(connection, mutator.plan("delete", res, spec, spec).operations)
        assert current() is None
        return apis

    return key, apis, delete


def test_new_security_group(connection: Connection, vpc: str) -> None:
    graph = ResourceGraph()
    found = fetch_current(registry, *connection, [ResourceKey("ec2.vpc", vpc)])
    graph.add("ec2.vpc", found.values())
    fields = {
        "group_name": "created",
        "description": "made here",
        "vpc_id": vpc,
        "ingress": [rule("tcp", "443", {"source": "198.51.100.0/24"}, "office")],
        "tags": {"team": "web"},
    }
    _, apis, delete = create_and_delete(connection, "ec2.security-group", graph, fields)
    assert apis == ["CreateSecurityGroup", "AuthorizeSecurityGroupIngress"]
    assert delete() == ["DeleteSecurityGroup"]


def test_routes_and_addresses(connection: Connection, vpc: str, change: Change) -> None:
    ec2 = connection[0].client("ec2")
    gateway = ec2.create_internet_gateway()["InternetGateway"]["InternetGatewayId"]
    ec2.attach_internet_gateway(InternetGatewayId=gateway, VpcId=vpc)
    subnet = ec2.create_subnet(VpcId=vpc, CidrBlock="10.50.7.0/24")["Subnet"]["SubnetId"]
    first, second = (
        ec2.create_network_interface(SubnetId=subnet)["NetworkInterface"]["NetworkInterfaceId"]
        for _ in range(2)
    )
    table = ec2.create_route_table(VpcId=vpc)["RouteTable"]["RouteTableId"]
    key = ResourceKey("ec2.route-table", table)
    outside = {"destination": "0.0.0.0/0", "target": gateway}
    lab = {"destination": "192.0.2.0/24", "target": first}
    assert change(key, {"routes": [outside, lab]}) == ["CreateRoute", "CreateRoute"]
    assert change(key, {"routes": [{**lab, "target": second}]}) == ["ReplaceRoute", "DeleteRoute"]

    key = ResourceKey("ec2.elastic-ip", ec2.allocate_address(Domain="vpc")["AllocationId"])
    assert change(key, {"associated_with": first}) == ["AssociateAddress"]
    assert change(key, {"associated_with": second}) == ["AssociateAddress"]
    assert change(key, {"associated_with": ""}) == ["DisassociateAddress"]


def test_listener_rules(connection: Connection, vpc: str, change: Change) -> None:
    ec2, elbv2 = (connection[0].client(name) for name in ("ec2", "elbv2"))
    zones = [zone["ZoneName"] for zone in ec2.describe_availability_zones()["AvailabilityZones"]]
    subnets = [
        ec2.create_subnet(VpcId=vpc, CidrBlock=f"10.50.{8 + i}.0/24", AvailabilityZone=zone)[
            "Subnet"
        ]["SubnetId"]
        for i, zone in enumerate(zones[:2])
    ]
    balancer = elbv2.create_load_balancer(Name="edit", Subnets=subnets, Scheme="internal")
    arns = [
        elbv2.create_target_group(
            Name=f"rule-{i}", Protocol="HTTP", Port=80, VpcId=vpc, TargetType="ip"
        )["TargetGroups"][0]["TargetGroupArn"]
        for i in range(2)
    ]
    listener = elbv2.create_listener(
        LoadBalancerArn=balancer["LoadBalancers"][0]["LoadBalancerArn"],
        Protocol="HTTP",
        Port=80,
        DefaultActions=[{"Type": "forward", "TargetGroupArn": arns[0]}],
    )["Listeners"][0]["ListenerArn"]
    graph = ResourceGraph()
    found = fetch_current(registry, *connection, [ResourceKey("elbv2.listener", listener)])
    graph.add("elbv2.listener", found.values())

    def forward(arn: str) -> dict[str, Any]:
        return {"type": "forward", "target_groups": [{"arn": arn}]}

    def paths(value: str) -> list[dict[str, Any]]:
        return [{"field": "path-pattern", "values": [value]}]

    fields = {"conditions": paths("/a/*"), "action": forward(arns[0])}
    key, apis, delete = create_and_delete(connection, "elbv2.listener-rule", graph, fields)
    assert apis == ["CreateRule"]
    edited = {"conditions": paths("/b/*"), "action": forward(arns[1]), "priority": "30"}
    assert change(key, edited) == ["ModifyRule", "SetRulePriorities"]
    assert delete() == ["DeleteRule"]
