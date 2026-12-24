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
from aws_ops_pane.core.model import ResourceKey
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
        assert mutator.plan("update", after, mutator.to_spec(after, graph), new).operations == ()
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
