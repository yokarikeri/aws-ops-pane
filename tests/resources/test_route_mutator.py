"""Editing routes and Elastic IP associations (CAT-05, §4.1)."""

from typing import Any

import pytest
from pydantic import ValidationError

from aws_ops_pane.core.graph import LoadState, LoadStatus, ResourceGraph
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.mutator import Operation
from aws_ops_pane.resources.ec2.association import ElasticIpMutator, ElasticIpSpec
from aws_ops_pane.resources.ec2.routes import Route, RouteTableMutator, RouteTableSpec
from tests.helpers import make_resource

ROUTES = RouteTableMutator()
ADDRESSES = ElasticIpMutator()
LOCAL = {
    "DestinationCidrBlock": "10.0.0.0/16",
    "GatewayId": "local",
    "Origin": "CreateRouteTable",
    "State": "active",
}
ENDPOINT = {
    "DestinationPrefixListId": "pl-0a",
    "GatewayId": "vpce-0a",
    "Origin": "CreateRoute",
    "State": "active",
}


def route(destination: str, field: str, target: str, state: str = "active") -> dict[str, Any]:
    return {
        "DestinationCidrBlock": destination,
        field: target,
        "Origin": "CreateRoute",
        "State": state,
    }


DEFAULT = route("0.0.0.0/0", "GatewayId", "igw-0a")
OLD_PEER = route("172.16.0.0/12", "VpcPeeringConnectionId", "pcx-0a", "blackhole")


def table(*routes: dict[str, Any]) -> Resource:
    raw = {"RouteTableId": "rtb-1", "VpcId": "vpc-1", "Routes": [LOCAL, ENDPOINT, *routes]}
    return make_resource("ec2.route-table", "rtb-1", raw)


def network() -> ResourceGraph:
    graph = ResourceGraph()
    interface = {"NetworkInterfaceId": "eni-0a", "Attachment": {"DeviceIndex": 0}}
    graph.add(
        "ec2.instance",
        [make_resource("ec2.instance", "i-0a", {"NetworkInterfaces": [interface]})],
    )
    graph.add(
        "ec2.network-interface",
        [
            make_resource("ec2.network-interface", "eni-0a", {"PrivateIpAddress": "10.0.0.5"}),
            make_resource("ec2.network-interface", "eni-0b", {"PrivateIpAddress": "10.0.0.6"}),
        ],
    )
    graph.set_status("ec2.network-interface", LoadStatus(LoadState.OK, count=2))
    return graph


def change_routes(res: Resource, *routes: tuple[str, str]) -> list[Operation]:
    graph = network()
    old = ROUTES.to_spec(res, graph)
    written = [{"destination": destination, "target": target} for destination, target in routes]
    new = RouteTableSpec.model_validate({**old.model_dump(), "routes": written})
    new = ROUTES.resolve(res, new, graph)
    return list(ROUTES.plan("update", res, old, new).operations)


def test_only_routes_of_the_user_are_edited() -> None:
    res = table(DEFAULT, OLD_PEER)
    spec = ROUTES.to_spec(res, ResourceGraph())
    assert [item.text for item in spec.routes] == [
        "0.0.0.0/0 -> igw-0a",
        "172.16.0.0/12 -> pcx-0a",
    ]
    notes = "\n".join(ROUTES.notes(res)["routes"])
    assert "10.0.0.0/16 -> local" in notes and "pl-0a -> vpce-0a" in notes
    assert notes.index("Blackhole") < notes.index("172.16.0.0/12 -> pcx-0a")


def test_add_replace_remove() -> None:
    add, replace, remove = change_routes(
        table(DEFAULT, OLD_PEER), ("0.0.0.0/0", "nat-0a"), ("2001:DB8::/32", "eigw-0a")
    )
    assert (add.api, add.params) == (
        "CreateRoute",
        {
            "RouteTableId": "rtb-1",
            "DestinationIpv6CidrBlock": "2001:db8::/32",
            "EgressOnlyInternetGatewayId": "eigw-0a",
        },
    )
    assert replace.api == "ReplaceRoute" and replace.params["NatGatewayId"] == "nat-0a"
    assert (remove.api, remove.params) == (
        "DeleteRoute",
        {"RouteTableId": "rtb-1", "DestinationCidrBlock": "172.16.0.0/12"},
    )


def test_an_instance_stands_for_its_interface() -> None:
    (add,) = change_routes(table(), ("192.0.2.0/24", "i-0a"))
    assert add.params["NetworkInterfaceId"] == "eni-0a"
    with pytest.raises(ValueError, match="cannot find"):
        change_routes(table(), ("192.0.2.0/24", "i-0b"))


@pytest.mark.parametrize(
    ("destination", "target", "message"),
    [
        ("10.0.0.5/16", "igw-0a", "host bits"),
        ("everything", "igw-0a", "must be a CIDR"),
        ("0.0.0.0/0", "local", "must be igw-"),
        ("0.0.0.0/0", "sg-0a", "must be igw-"),
    ],
)
def test_wrong_routes(destination: str, target: str, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Route(destination=destination, target=target)


def test_duplicate_destination_and_unknown_interface() -> None:
    with pytest.raises(ValidationError, match="twice"):
        change_routes(table(), ("0.0.0.0/0", "igw-0a"), ("0.0.0.0/0", "nat-0a"))
    old = ROUTES.to_spec(table(), ResourceGraph())
    new = old.model_copy(update={"routes": (Route(destination="0.0.0.0/0", target="eni-0f"),)})
    (issue,) = ROUTES.validate(old, new, network())
    assert issue.severity == "warning"


# --------------------------------------------------------------------------- Elastic IP


def address(**raw: str) -> Resource:
    return make_resource(
        "ec2.elastic-ip", "eipalloc-1", {"PublicIp": "203.0.113.1", **raw}, name="203.0.113.1"
    )


USED = address(
    AssociationId="eipassoc-1",
    InstanceId="i-0a",
    NetworkInterfaceId="eni-0a",
    PrivateIpAddress="10.0.0.5",
)


def change_address(
    res: Resource, graph: ResourceGraph, **fields: str
) -> tuple[list[Operation], ElasticIpSpec]:
    old = ADDRESSES.to_spec(res, graph)
    new = ElasticIpSpec.model_validate({**old.model_dump(), **fields})
    new = ADDRESSES.resolve(res, new, graph)
    return list(ADDRESSES.plan("update", res, old, new).operations), new


def test_associate_move_and_disassociate() -> None:
    graph = network()
    (associate,), _ = change_address(address(), graph, associated_with="i-0a")
    assert associate.params == {
        "AllocationId": "eipalloc-1",
        "NetworkInterfaceId": "eni-0a",
        "PrivateIpAddress": "10.0.0.5",
        "AllowReassociation": True,
    }
    (move,), new = change_address(USED, graph, associated_with="eni-0b")
    assert move.api == "AssociateAddress" and new.private_ip == "10.0.0.6"
    (leave,), _ = change_address(USED, graph, associated_with="")
    assert (leave.api, leave.params) == ("DisassociateAddress", {"AssociationId": "eipassoc-1"})
    assert change_address(USED, graph, associated_with="i-0a")[0] == []


def test_unknown_interface_is_not_associated_twice() -> None:
    res = address(
        AssociationId="eipassoc-1", NetworkInterfaceId="eni-0c", PrivateIpAddress="10.0.0.9"
    )
    assert change_address(res, network(), private_ip="")[0] == []


def test_what_an_association_touches() -> None:
    graph = network()
    operations, new = change_address(USED, graph, associated_with="eni-0b")
    plan = ADDRESSES.plan("update", USED, ADDRESSES.to_spec(USED, graph), new)
    assert ADDRESSES.scope(USED, plan) == (
        USED.key,
        ResourceKey("ec2.network-interface", "eni-0a"),
        ResourceKey("ec2.network-interface", "eni-0b"),
        ResourceKey("ec2.instance", "i-0a"),
    )
    other = make_resource(
        "ec2.elastic-ip",
        "eipalloc-2",
        {
            "PublicIp": "203.0.113.2",
            "NetworkInterfaceId": "eni-0b",
            "PrivateIpAddress": "10.0.0.6",
        },
    )
    graph.add("ec2.elastic-ip", [other])
    (issue,) = ADDRESSES.validate(ADDRESSES.to_spec(USED, graph), new, graph)
    assert "203.0.113.2" in issue.message and len(operations) == 1


def test_aws_chooses_the_private_address() -> None:
    _, new = change_address(address(), network(), associated_with="eni-0c")
    assert new.private_ip == ""
    actual = new.model_copy(update={"private_ip": "10.0.0.9"})
    assert ADDRESSES.reached(new, actual)
