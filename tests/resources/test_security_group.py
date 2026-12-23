"""ec2.security-group against moto (CAT-02)."""

from typing import Any

import pytest

from aws_ops_pane.core.adapter import DetailTable
from aws_ops_pane.core.graph import LoadState, ResourceGraph
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.registry import registry
from tests.helpers import make_resource
from tests.resources.helpers import cell, load, name_tag

TYPE_ID = "ec2.security-group"


def _tables(graph: ResourceGraph, res: Resource) -> tuple[DetailTable, DetailTable]:
    adapter = registry.get(TYPE_ID)
    assert adapter is not None
    ingress, egress = adapter.detail_tables(res, graph)
    return ingress, egress


def test_columns_rules_and_relations(ec2: Any) -> None:  # CAT-02
    vpc = ec2.create_vpc(CidrBlock="10.0.0.0/16", TagSpecifications=name_tag("main", "vpc"))
    vpc_id = vpc["Vpc"]["VpcId"]
    alb = ec2.create_security_group(GroupName="alb", Description="Public entry", VpcId=vpc_id)
    alb_id = alb["GroupId"]
    web_id = ec2.create_security_group(
        GroupName="web",
        Description="Web servers",
        VpcId=vpc_id,
        TagSpecifications=name_tag("web-servers", "security-group"),
    )["GroupId"]
    ec2.authorize_security_group_ingress(
        GroupId=web_id,
        IpPermissions=[
            {
                "IpProtocol": "tcp",
                "FromPort": 443,
                "ToPort": 443,
                "IpRanges": [
                    {"CidrIp": "10.0.0.0/8", "Description": "internal"},
                    {"CidrIp": "192.0.2.0/24"},
                ],
                "UserIdGroupPairs": [{"GroupId": alb_id}],
            },
            {
                "IpProtocol": "-1",
                "UserIdGroupPairs": [{"GroupId": web_id}],
            },
        ],
    )

    graph = load()
    assert graph.status(TYPE_ID).state is LoadState.OK
    web, entry = ResourceKey(TYPE_ID, web_id), ResourceKey(TYPE_ID, alb_id)
    assert cell(graph, web, "name") == "web-servers"  # the Name tag wins
    assert cell(graph, entry, "name") == "alb"  # falls back to the group name
    assert cell(graph, web, "group_name") == "web"
    assert cell(graph, web, "description") == "Web servers"
    assert cell(graph, web, "vpc") == "main"
    assert cell(graph, web, "ingress_count") == 4  # one per source
    assert cell(graph, web, "egress_count") == 1

    res = graph.get(web)
    assert res is not None
    ingress, egress = _tables(graph, res)
    assert set(ingress.rows) == {
        ("tcp", "443", "10.0.0.0/8", "internal"),
        ("tcp", "443", "192.0.2.0/24", ""),
        ("tcp", "443", f"alb ({alb_id})", ""),
        ("all", "all", f"web-servers ({web_id})", ""),
    }
    assert egress.rows == (("all", "all", "0.0.0.0/0", ""),)

    assert [ref.key for ref in graph.refs(web)["referenced_groups"]] == [entry]  # not itself
    assert [ref.key for ref in graph.refs(entry)["referencing_groups"]] == [web]
    assert "referencing_groups" not in graph.refs(web)
    in_vpc = {ref.key for ref in graph.refs(ResourceKey("ec2.vpc", vpc_id))["security_groups"]}
    assert {web, entry} <= in_vpc


@pytest.mark.parametrize(
    ("permission", "protocol", "ports"),
    [
        ({"IpProtocol": "tcp", "FromPort": 8000, "ToPort": 8080}, "tcp", "8000-8080"),
        ({"IpProtocol": "udp", "FromPort": 0, "ToPort": 65535}, "udp", "all"),
        ({"IpProtocol": "tcp", "FromPort": 0, "ToPort": 0}, "tcp", "0"),
        ({"IpProtocol": "icmp", "FromPort": 8, "ToPort": -1}, "icmp", "type 8"),
        ({"IpProtocol": "icmp", "FromPort": 3, "ToPort": 4}, "icmp", "type 3 code 4"),
        ({"IpProtocol": "icmpv6", "FromPort": -1, "ToPort": -1}, "icmpv6", "all"),
        ({"IpProtocol": "58"}, "icmpv6", "all"),
        ({"IpProtocol": "50"}, "50", "all"),
        ({"IpProtocol": "-1"}, "all", "all"),
    ],
)
def test_protocols_and_ports(permission: dict[str, Any], protocol: str, ports: str) -> None:
    raw = {"IpPermissions": [{**permission, "Ipv6Ranges": [{"CidrIpv6": "::/0"}]}]}
    ingress, egress = _tables(ResourceGraph(), make_resource(TYPE_ID, "sg-1", raw))
    assert ingress.rows == ((protocol, ports, "::/0", ""),)
    assert egress.rows == ()


def test_peers_outside_the_graph() -> None:  # CAT-02, RES-05
    raw = {
        "OwnerId": "123456789012",
        "IpPermissionsEgress": [
            {
                "IpProtocol": "-1",
                "PrefixListIds": [{"PrefixListId": "pl-1"}],
                "UserIdGroupPairs": [
                    {"GroupId": "sg-same", "UserId": "123456789012"},
                    {"GroupId": "sg-other", "UserId": "210987654321"},
                ],
            }
        ],
    }
    _ingress, egress = _tables(ResourceGraph(), make_resource(TYPE_ID, "sg-1", raw))
    assert [row[2] for row in egress.rows] == ["pl-1", "sg-same", "210987654321/sg-other"]


def test_denied(ec2: Any, deny: Any) -> None:  # RES-07
    deny("DescribeSecurityGroups")
    graph = load()
    status = graph.status(TYPE_ID)
    assert status.state is LoadState.DENIED
    assert status.message == "Access denied: ec2:DescribeSecurityGroups"
    assert graph.status("ec2.vpc").state is LoadState.OK
