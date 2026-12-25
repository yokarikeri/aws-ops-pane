"""Internet, NAT and transit gateways and VPC endpoints (CAT-06)."""

from collections.abc import Collection
from typing import Any

import pytest
from botocore.exceptions import ClientError

from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.fetcher import AwsFetchContext, fetch_current
from aws_ops_pane.core.errors import AwsApiError
from aws_ops_pane.core.graph import LoadState, ResourceGraph
from aws_ops_pane.core.model import ResourceKey
from aws_ops_pane.core.registry import registry
from tests.aws_stack import build_stack
from tests.conftest import TEST_REGION
from tests.helpers import make_resource
from tests.resources.helpers import CONTEXT, cell, load

TYPES = {
    "ec2.internet-gateway": "DescribeInternetGateways",
    "ec2.nat-gateway": "DescribeNatGateways",
    "ec2.vpc-endpoint": "DescribeVpcEndpoints",
    "ec2.transit-gateway": "DescribeTransitGateways",
}


def _targets(graph: ResourceGraph, key: ResourceKey, relation: str) -> list[str]:
    return [ref.key.id for ref in graph.refs(key).get(relation, ())]


def test_gateways_and_what_they_belong_to(ec2: Any) -> None:  # CAT-06
    stack = build_stack(ClientFactory(None, TEST_REGION), TEST_REGION)
    graph = load()
    internet = ResourceKey("ec2.internet-gateway", stack.internet_gateway)
    nat = ResourceKey("ec2.nat-gateway", stack.nat_gateway)
    endpoint = ResourceKey("ec2.vpc-endpoint", stack.endpoint)
    transit = ResourceKey("ec2.transit-gateway", stack.transit_gateway)

    assert [cell(graph, key, "name") for key in (internet, nat, endpoint, transit)] == [
        "main",
        "nat",
        "s3",
        "hub",
    ]
    assert [cell(graph, key, "vpc") for key in (internet, nat, endpoint)] == ["main"] * 3
    assert cell(graph, nat, "subnet") == "app-a"
    (address,) = _targets(graph, nat, "elastic_ips")
    assert cell(graph, nat, "public_ip") == [
        cell(graph, ResourceKey("ec2.elastic-ip", address), "public_ip")
    ]
    assert cell(graph, endpoint, "service") == f"com.amazonaws.{TEST_REGION}.s3"
    assert cell(graph, transit, "description") == "hub"
    assert cell(graph, transit, "asn") == 64512

    table = ResourceKey("ec2.route-table", stack.route_table)
    assert _targets(graph, table, "route_internet_gateways") == [internet.id]
    assert _targets(graph, internet, "route_tables") == [table.id]
    assert _targets(graph, table, "vpc_endpoints") == [endpoint.id]
    assert _targets(graph, endpoint, "route_tables") == [table.id]
    vpc = ResourceKey("ec2.vpc", stack.vpc)
    for relation in ("internet_gateways", "nat_gateways", "vpc_endpoints"):
        assert len(_targets(graph, vpc, relation)) == 1, relation


def test_every_kind_of_route_target_is_told_apart() -> None:  # CAT-06
    routes = [
        {"GatewayId": "local"},
        {"GatewayId": "igw-1"},
        {"GatewayId": "vgw-1"},
        {"GatewayId": "vpce-1"},
        {"NatGatewayId": "nat-1"},
        {"TransitGatewayId": "tgw-1"},
        {"VpcPeeringConnectionId": "pcx-1"},
    ]
    # The endpoint lists the route table as well: still one reference on either side.
    table = make_resource("ec2.route-table", "rtb-1", {"Routes": routes})
    endpoint = make_resource("ec2.vpc-endpoint", "vpce-1", {"RouteTableIds": ["rtb-1"]})
    graph = ResourceGraph()
    graph.add(table.key.type_id, [table])
    graph.add(endpoint.key.type_id, [endpoint])
    graph.link(registry.relations_for)
    found = {name: [ref.key.id for ref in refs] for name, refs in graph.refs(table.key).items()}
    assert found == {
        "route_internet_gateways": ["igw-1"],
        "route_nat_gateways": ["nat-1"],
        "vpc_endpoints": ["vpce-1"],
        "route_transit_gateways": ["tgw-1"],
    }
    assert _targets(graph, endpoint.key, "route_tables") == ["rtb-1"]


def test_interface_endpoint(ec2: Any) -> None:  # CAT-06
    vpc = ec2.create_vpc(CidrBlock="10.0.0.0/16")["Vpc"]["VpcId"]
    subnet = ec2.create_subnet(VpcId=vpc, CidrBlock="10.0.1.0/24")["Subnet"]["SubnetId"]
    group = ec2.create_security_group(GroupName="ep", Description="ep", VpcId=vpc)["GroupId"]
    created = ec2.create_vpc_endpoint(
        VpcId=vpc,
        ServiceName=f"com.amazonaws.{TEST_REGION}.ssm",
        VpcEndpointType="Interface",
        SubnetIds=[subnet],
        SecurityGroupIds=[group],
    )["VpcEndpoint"]
    graph = load()
    key = ResourceKey("ec2.vpc-endpoint", created["VpcEndpointId"])
    assert _targets(graph, key, "subnets") == [subnet]
    assert _targets(graph, key, "security_groups") == [group]
    (interface,) = _targets(graph, key, "network_interfaces")
    assert _targets(graph, ResourceKey("ec2.network-interface", interface), "vpc_endpoints") == [
        key.id
    ]
    adapter, res = registry.get(key.type_id), graph.get(key)
    assert adapter is not None and res is not None
    policy = next(field for field in adapter.detail_fields(res) if field.key == "policy")
    text = policy.evaluate(res, graph)
    assert isinstance(text, str) and '\n  "Statement": [' in text


@pytest.mark.usefixtures("ec2")
def test_nothing_there() -> None:  # CAT-06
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


@pytest.mark.parametrize("type_id", ["ec2.vpc-endpoint", "ec2.launch-template"])
@pytest.mark.parametrize(
    ("code", "gone"),
    [
        ("InvalidVpcEndpointId.NotFound", True),
        ("InvalidLaunchTemplateId.Malformed", True),
        ("RequestLimitExceeded", False),
    ],
)
@pytest.mark.usefixtures("ec2")
def test_read_by_id_param(
    monkeypatch: pytest.MonkeyPatch, type_id: str, code: str, gone: bool
) -> None:
    """RES-10: AWS rejects an unknown id here, unlike moto and unlike a filter."""

    def fail(*_args: Any, **_params: Any) -> Collection[Any]:
        raise ClientError({"Error": {"Code": code, "Message": "x"}}, "Describe")

    adapter = registry.get(type_id)
    assert adapter is not None
    monkeypatch.setattr(type(adapter), "items", fail)
    clients = ClientFactory(None, TEST_REGION)
    key = ResourceKey(type_id, "x-0123456789abcdef0")
    if gone:
        assert fetch_current(registry, clients, CONTEXT, [key]) == {}
        assert list(adapter.fetch_ids(AwsFetchContext(clients, CONTEXT, {}), [])) == []
    else:
        with pytest.raises(AwsApiError):
            fetch_current(registry, clients, CONTEXT, [key])
