"""Editing the routes of a route table (CAT-05, §4.1)."""

import re
from collections.abc import Mapping, Sequence
from ipaddress import ip_network
from typing import Annotated, Any

from pydantic import AfterValidator

from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.mutator import Issue, Operation, Plan, Spec, SpecField
from aws_ops_pane.resources.ec2.interfaces import interface_of, is_unknown_interface
from aws_ops_pane.resources.ec2.tagging import Ec2TagApi
from aws_ops_pane.resources.tags import TagsSpec, user_tags

DESTINATION_FIELDS = (
    "DestinationCidrBlock",
    "DestinationIpv6CidrBlock",
    "DestinationPrefixListId",
)
TARGET_FIELDS = (
    "GatewayId",
    "NatGatewayId",
    "TransitGatewayId",
    "VpcPeeringConnectionId",
    "NetworkInterfaceId",
    "InstanceId",
    "EgressOnlyInternetGatewayId",
    "LocalGatewayId",
    "CarrierGatewayId",
    "CoreNetworkArn",
)
_PARAMETERS = {
    "igw": "GatewayId",
    "vgw": "GatewayId",
    "vpce": "VpcEndpointId",
    "nat": "NatGatewayId",
    "tgw": "TransitGatewayId",
    "pcx": "VpcPeeringConnectionId",
    "eni": "NetworkInterfaceId",
    "eigw": "EgressOnlyInternetGatewayId",
    "lgw": "LocalGatewayId",
    "cagw": "CarrierGatewayId",
}
_ID = re.compile(r"^([a-z]+)-[0-9a-f]+$")
_CORE_NETWORK = re.compile(r"^arn:[^:]+:networkmanager:.*:core-network/")


def first(route: Mapping[str, Any], fields: Sequence[str]) -> str:
    return next((str(route[field]) for field in fields if route.get(field)), "?")


def _target_parameter(target: str) -> str | None:
    """The name of the API parameter that takes ``target``."""
    if _CORE_NETWORK.match(target):
        return "CoreNetworkArn"
    match = _ID.match(target)
    return _PARAMETERS.get(match[1]) if match else None


def _destination(value: str) -> str:
    text = value.strip()
    if re.match(r"^pl-[0-9a-f]+$", text):
        return text
    try:
        return str(ip_network(text))
    except ValueError as exc:
        raise ValueError(t("mutation.route.destination", message=str(exc))) from None


def _target(value: str) -> str:
    text = value.strip()
    if _target_parameter(text) is None and not re.match(r"^i-[0-9a-f]+$", text):
        raise ValueError(t("mutation.route.target"))
    return text


class Route(Spec):
    destination: Annotated[str, AfterValidator(_destination)]
    target: Annotated[str, AfterValidator(_target)]

    @property
    def text(self) -> str:
        return f"{self.destination} -> {self.target}"


def _unique(routes: tuple[Route, ...]) -> tuple[Route, ...]:
    seen: set[str] = set()
    for route in routes:
        if route.destination in seen:
            raise ValueError(t("mutation.route.duplicate", destination=route.destination))
        seen.add(route.destination)
    return tuple(sorted(routes, key=lambda route: route.destination))


class RouteTableSpec(TagsSpec):
    vpc_id: Annotated[str, SpecField("col.vpc_id", read_only=True)]
    routes: Annotated[
        tuple[Route, ...],
        SpecField("spec.ec2.route-table.routes", item_key=("destination",)),
        AfterValidator(_unique),
    ]


def _is_editable(route: Mapping[str, Any]) -> bool:
    """Not the local route, a propagated one or that of a gateway endpoint."""
    target = first(route, TARGET_FIELDS)
    endpoint = target.startswith("vpce-") and bool(route.get("DestinationPrefixListId"))
    return (
        route.get("Origin") == "CreateRoute"
        and not endpoint
        and _target_parameter(target) is not None
    )


def _line(route: Mapping[str, Any]) -> str:
    return f"{first(route, DESTINATION_FIELDS)} -> {first(route, TARGET_FIELDS)}"


class RouteTableMutator(Ec2TagApi[RouteTableSpec]):
    """Routes and tags. Traffic that is still wanted is routed before anything is removed."""

    spec_model = RouteTableSpec

    def to_spec(self, res: Resource, graph: ResourceGraph) -> RouteTableSpec:
        routes = [
            {"destination": first(route, DESTINATION_FIELDS), "target": first(route, TARGET_FIELDS)}
            for route in res.raw.get("Routes") or []
            if _is_editable(route)
        ]
        return RouteTableSpec.model_validate(
            {"vpc_id": res.raw.get("VpcId", ""), "routes": routes, "tags": user_tags(res)}
        )

    def notes(self, res: Resource) -> Mapping[str, Sequence[str]]:
        routes = res.raw.get("Routes") or []
        fixed = [_line(route) for route in routes if not _is_editable(route)]
        dead = [
            _line(route)
            for route in routes
            if _is_editable(route) and route.get("State") == "blackhole"
        ]
        lines = []
        if fixed:
            lines += [t("spec.ec2.route-table.fixed"), *(f"  {line}" for line in sorted(fixed))]
        if dead:
            lines += [t("spec.ec2.route-table.blackhole"), *(f"  {line}" for line in sorted(dead))]
        return {**super().notes(res), "routes": lines}

    def resolve(
        self, current: Resource | None, new: RouteTableSpec, graph: ResourceGraph
    ) -> RouteTableSpec:
        """AWS reports the interface even if the route was written with an instance."""
        routes = tuple(
            route.model_copy(update={"target": interface_of(route.target, graph)})
            for route in new.routes
        )
        return new.model_copy(update={"routes": routes})

    def validate(
        self, old: RouteTableSpec, new: RouteTableSpec, graph: ResourceGraph
    ) -> Sequence[Issue]:
        known = {route.target for route in old.routes}
        return [
            Issue(
                "warning",
                t("mutation.unknown_interface", id=route.target),
                ("routes", index, "target"),
            )
            for index, route in enumerate(new.routes)
            if route.target not in known and is_unknown_interface(route.target, graph)
        ]

    def plan(
        self, action: str, current: Resource, old: RouteTableSpec, new: RouteTableSpec
    ) -> Plan:
        present = {route.destination: route for route in old.routes}
        wanted = {route.destination: route for route in new.routes}

        def call(api: str, message: str, route: Route, *, target: bool = True) -> Operation:
            params = {"RouteTableId": current.key.id, **_destination_parameter(route.destination)}
            if target:
                parameter = _target_parameter(route.target)
                assert parameter is not None
                params[parameter] = route.target
            return Operation("ec2", api, params, t(message, route=route.text))

        operations = [
            call("CreateRoute", "mutation.route.add", route)
            for destination, route in wanted.items()
            if destination not in present
        ]
        operations += [
            call("ReplaceRoute", "mutation.route.replace", route)
            for destination, route in wanted.items()
            if destination in present and present[destination] != route
        ]
        operations += [
            call("DeleteRoute", "mutation.route.remove", route, target=False)
            for destination, route in present.items()
            if destination not in wanted
        ]
        return Plan((*operations, *self.tag_operations(current, old, new)))


def _destination_parameter(destination: str) -> dict[str, str]:
    if destination.startswith("pl-"):
        return {"DestinationPrefixListId": destination}
    if ":" in destination:
        return {"DestinationIpv6CidrBlock": destination}
    return {"DestinationCidrBlock": destination}
