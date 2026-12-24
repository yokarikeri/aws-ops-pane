"""Editing security group rules (CAT-05, §4.1)."""

from typing import Any

import pytest
from pydantic import ValidationError

from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.mutator import Operation
from aws_ops_pane.resources.ec2.rules import (
    EgressRule,
    IngressRule,
    SecurityGroupMutator,
    SecurityGroupSpec,
)
from tests.helpers import make_resource

MUTATOR = SecurityGroupMutator()
GRAPH = ResourceGraph()
OWNER = "123456789012"
HTTPS: dict[str, Any] = {"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443}
EVERYTHING = {"IpProtocol": "-1", "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}


def group(ingress: list[dict[str, Any]], egress: list[dict[str, Any]] | None = None) -> Resource:
    raw = {
        "GroupId": "sg-1",
        "GroupName": "web",
        "Description": "Web",
        "VpcId": "vpc-1",
        "OwnerId": OWNER,
        "IpPermissions": ingress,
        "IpPermissionsEgress": egress or [],
    }
    return make_resource("ec2.security-group", "sg-1", raw)


def operations(res: Resource, **changes: Any) -> tuple[Operation, ...]:
    old = MUTATOR.to_spec(res, GRAPH)
    data = {**old.model_dump(), **changes}
    new = MUTATOR.resolve(res, SecurityGroupSpec.model_validate(data), GRAPH)
    return MUTATOR.plan("update", res, old, new).operations


def rule(protocol: str, ports: str, source: str, **more: str) -> dict[str, str]:
    return {"protocol": protocol, "ports": ports, "source": source, **more}


def normal(protocol: str, ports: str, source: str = "10.0.0.0/8") -> tuple[str, str, str]:
    found = IngressRule(protocol=protocol, ports=ports, source=source)
    return found.protocol, found.ports, found.source


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        (("6", "0-65535"), ("tcp", "all", "10.0.0.0/8")),
        (("UDP", "53 - 53"), ("udp", "53", "10.0.0.0/8")),
        (("icmp", "Type 3  code 4"), ("icmp", "type 3 code 4", "10.0.0.0/8")),
        (("-1", "all", "2001:DB8:0::/32"), ("all", "all", "2001:db8::/32")),
        (("50", "all", "pl-0a1b"), ("50", "all", "pl-0a1b")),
        (("tcp", "1-2", f"{OWNER}/sg-0a"), ("tcp", "1-2", f"{OWNER}/sg-0a")),
    ],
)
def test_normal_form(written: tuple[str, ...], expected: tuple[str, str, str]) -> None:
    assert normal(*written) == expected


@pytest.mark.parametrize(
    ("written", "message"),
    [
        (("http", "80"), "must be tcp"),
        (("300", "all"), "must be tcp"),
        (("tcp", "8080-80"), "smaller one first"),
        (("tcp", "70000"), "between 0 and 65535"),
        (("tcp", "http"), "must be all, a port"),
        (("icmp", "8"), "type 3"),
        (("all", "443"), "must be all for protocol all"),
        (("50", "443"), "must be all for protocol 50"),
        (("tcp", "80", "10.0.0.5/16"), "10.0.0.0/16"),
        (("tcp", "80", "10.0.0.5"), "10.0.0.5/32"),
        (("tcp", "80", "2001:db8::1/64"), "2001:db8::/64"),
        (("tcp", "80", "anywhere"), "must be a CIDR"),
        (("tcp", "80", "sg-XYZ"), "must be a CIDR"),
    ],
)
def test_mistakes(written: tuple[str, ...], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        normal(*written)


def test_descriptions_and_duplicates() -> None:
    assert (
        IngressRule(protocol="tcp", ports="1", source="10.0.0.0/8", description="").description
        is None
    )
    with pytest.raises(ValidationError, match="255 characters"):
        EgressRule(protocol="tcp", ports="1", destination="10.0.0.0/8", description="日本語")
    same = [rule("tcp", "443", "10.0.0.0/8"), rule("6", "443-443", "10.0.0.0/8", description="x")]
    with pytest.raises(ValidationError, match="twice"):
        operations(group([]), ingress=same)
    own = [rule("tcp", "443", "sg-0a"), rule("tcp", "443", f"{OWNER}/sg-0a")]
    with pytest.raises(ValueError, match="twice"):
        operations(group([]), ingress=own)


def test_spec_has_one_source_per_rule() -> None:
    peers = {
        "IpRanges": [{"CidrIp": "10.0.0.0/8", "Description": "a"}, {"CidrIp": "192.0.2.0/24"}],
        "UserIdGroupPairs": [
            {"GroupId": "sg-0a", "UserId": OWNER},
            {"GroupId": "sg-0b", "UserId": "210987654321"},
        ],
    }
    spec = MUTATOR.to_spec(group([{**HTTPS, **peers}], [EVERYTHING]), GRAPH)
    assert [item.source for item in spec.ingress] == [
        "10.0.0.0/8",
        "192.0.2.0/24",
        "210987654321/sg-0b",
        "sg-0a",
    ]
    assert spec.ingress[0].description == "a"
    assert [item.text for item in spec.egress] == ["all/all 0.0.0.0/0"]


def test_adds_before_it_removes_and_uses_the_spelling_of_aws() -> None:
    odd = {
        "IpProtocol": "tcp",
        "FromPort": 0,
        "ToPort": 65535,
        "IpRanges": [{"CidrIp": "10.0.0.0/8", "Description": "old"}],
    }
    res = group([odd], [EVERYTHING])
    add, revoke_in, revoke_out = operations(
        res, ingress=[rule("tcp", "443", "sg-0a", description="web")], egress=[]
    )
    assert add.api == "AuthorizeSecurityGroupIngress"
    pair = {"GroupId": "sg-0a", "Description": "web"}
    assert add.params["IpPermissions"] == [{**HTTPS, "UserIdGroupPairs": [pair]}]
    assert revoke_in.api == "RevokeSecurityGroupIngress"
    assert revoke_in.params["IpPermissions"] == [{**odd, "IpRanges": [{"CidrIp": "10.0.0.0/8"}]}]
    assert revoke_out.api == "RevokeSecurityGroupEgress"
    assert revoke_out.params["IpPermissions"] == [EVERYTHING]


def test_description_only() -> None:
    res = group([{**HTTPS, "IpRanges": [{"CidrIp": "10.0.0.0/8", "Description": "a"}]}])
    (change,) = operations(res, ingress=[rule("tcp", "443", "10.0.0.0/8", description="b")])
    assert change.api == "UpdateSecurityGroupRuleDescriptionsIngress"
    (removal,) = operations(res, ingress=[rule("tcp", "443", "10.0.0.0/8")])
    assert removal.params["IpPermissions"] == [{**HTTPS, "IpRanges": [{"CidrIp": "10.0.0.0/8"}]}]
    assert operations(res) == ()


@pytest.mark.parametrize(
    ("protocol", "ports", "expected"),
    [
        ("tcp", "all", {"IpProtocol": "tcp", "FromPort": 0, "ToPort": 65535}),
        ("udp", "1-9", {"IpProtocol": "udp", "FromPort": 1, "ToPort": 9}),
        ("icmp", "all", {"IpProtocol": "icmp", "FromPort": -1, "ToPort": -1}),
        ("icmpv6", "type 128", {"IpProtocol": "icmpv6", "FromPort": 128, "ToPort": -1}),
        ("icmp", "type 3 code 4", {"IpProtocol": "icmp", "FromPort": 3, "ToPort": 4}),
        ("all", "all", {"IpProtocol": "-1"}),
        ("50", "all", {"IpProtocol": "50"}),
    ],
)
def test_ports_for_the_api(protocol: str, ports: str, expected: dict[str, Any]) -> None:
    (add,) = operations(group([]), ingress=[rule(protocol, ports, "10.0.0.0/8")])
    assert add.params["IpPermissions"] == [{**expected, "IpRanges": [{"CidrIp": "10.0.0.0/8"}]}]


def test_unknown_groups_are_a_warning() -> None:
    from aws_ops_pane.core.graph import LoadState, LoadStatus

    graph = ResourceGraph()
    graph.add("ec2.security-group", [group([])])
    graph.set_status("ec2.security-group", LoadStatus(LoadState.OK, count=1))
    old = MUTATOR.to_spec(group([]), graph)
    data = {
        **old.model_dump(),
        "ingress": [rule("tcp", "1", "sg-0f"), rule("tcp", "2", "10.0.0.0/8")],
    }
    (issue,) = MUTATOR.validate(old, SecurityGroupSpec.model_validate(data), graph)
    assert issue.severity == "warning" and "sg-0f" in issue.message
