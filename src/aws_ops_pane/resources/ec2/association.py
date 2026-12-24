"""Associating Elastic IP addresses (CAT-05, §4.1)."""

import re
from collections.abc import Sequence
from ipaddress import IPv4Address
from typing import Annotated, Any

from pydantic import AfterValidator

from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.mutator import Issue, Operation, Plan, SpecField
from aws_ops_pane.resources.ec2.interfaces import (
    INSTANCE,
    INTERFACE,
    interface_of,
    is_unknown_interface,
)
from aws_ops_pane.resources.ec2.tagging import Ec2TagApi
from aws_ops_pane.resources.tags import TagsSpec, user_tags

TYPE_ID = "ec2.elastic-ip"


def _attachment(value: str) -> str:
    text = value.strip()
    if text and not re.match(r"^(i|eni)-[0-9a-f]+$", text):
        raise ValueError(t("mutation.eip.target"))
    return text


def _address(value: str) -> str:
    text = value.strip()
    return str(IPv4Address(text)) if text else ""


class ElasticIpSpec(TagsSpec):
    public_ip: Annotated[str, SpecField("col.public_ip", read_only=True)]
    associated_with: Annotated[
        str, SpecField("spec.ec2.elastic-ip.associated_with"), AfterValidator(_attachment)
    ]
    private_ip: Annotated[
        str, SpecField("spec.ec2.elastic-ip.private_ip"), AfterValidator(_address)
    ]


class ElasticIpMutator(Ec2TagApi[ElasticIpSpec]):
    spec_model = ElasticIpSpec

    def to_spec(self, res: Resource, graph: ResourceGraph) -> ElasticIpSpec:
        return ElasticIpSpec(
            public_ip=res.raw.get("PublicIp") or "",
            associated_with=res.raw.get("NetworkInterfaceId") or "",
            private_ip=res.raw.get("PrivateIpAddress") or "",
            tags=user_tags(res),
        )

    def resolve(
        self, current: Resource | None, new: ElasticIpSpec, graph: ResourceGraph
    ) -> ElasticIpSpec:
        """The private address follows the interface, unless it was changed as well."""
        assert current is not None  # addresses are not allocated here
        old = self.to_spec(current, graph)
        interface = interface_of(new.associated_with, graph)
        private_ip = new.private_ip
        if not interface:
            private_ip = ""
        elif not private_ip or (interface != old.associated_with and private_ip == old.private_ip):
            res = graph.get(ResourceKey(INTERFACE, interface))
            if res is not None:
                private_ip = str(res.raw.get("PrivateIpAddress") or "")
            else:  # not loaded: AWS chooses, unless there is nothing to do
                private_ip = old.private_ip if interface == old.associated_with else ""
        return new.model_copy(update={"associated_with": interface, "private_ip": private_ip})

    def validate(
        self, old: ElasticIpSpec, new: ElasticIpSpec, graph: ResourceGraph
    ) -> Sequence[Issue]:
        target = new.associated_with
        if target == old.associated_with and new.private_ip == old.private_ip:
            return ()
        issues = []
        if is_unknown_interface(target, graph):
            issues.append(Issue("warning", t("mutation.unknown_interface", id=target)))
        for other in graph.resources(TYPE_ID) if target else ():
            found = other.raw.get("NetworkInterfaceId"), other.raw.get("PrivateIpAddress")
            if found == (target, new.private_ip) and other.raw.get("PublicIp") != new.public_ip:
                text = t("mutation.eip.displaces", address=other.raw.get("PublicIp"), id=target)
                issues.append(Issue("warning", text))
        return issues

    def plan(self, action: str, current: Resource, old: ElasticIpSpec, new: ElasticIpSpec) -> Plan:
        operations = []
        before = old.associated_with, old.private_ip
        if not new.associated_with:
            if old.associated_with:
                params: dict[str, Any] = {"AssociationId": current.raw["AssociationId"]}
                text = t("mutation.eip.disassociate", target=old.associated_with)
                operations.append(Operation("ec2", "DisassociateAddress", params, text))
        elif (new.associated_with, new.private_ip) != before:
            params = {
                "AllocationId": current.key.id,
                "NetworkInterfaceId": new.associated_with,
                "AllowReassociation": True,
            }
            if new.private_ip:
                params["PrivateIpAddress"] = new.private_ip
            target = " ".join(filter(None, (new.associated_with, new.private_ip)))
            text = t("mutation.eip.associate", target=target)
            operations.append(Operation("ec2", "AssociateAddress", params, text))
        return Plan((*operations, *self.tag_operations(current, old, new)))

    def reached(self, desired: ElasticIpSpec, actual: ElasticIpSpec) -> bool:
        """AWS chooses the primary private address if none is given."""
        if not desired.private_ip:
            desired = desired.model_copy(update={"private_ip": actual.private_ip})
        return actual == desired

    def scope(self, current: Resource, plan: Plan) -> Sequence[ResourceKey]:
        """The interfaces and the instance show the public address, too."""
        interfaces = [
            current.raw.get("NetworkInterfaceId"),
            *(operation.params.get("NetworkInterfaceId") for operation in plan.operations),
        ]
        moves = any(operation.api.endswith("Address") for operation in plan.operations)
        others = [ResourceKey(INTERFACE, item) for item in interfaces if item]
        if instance := current.raw.get("InstanceId"):
            others.append(ResourceKey(INSTANCE, instance))
        return tuple(dict.fromkeys((current.key, *(others if moves else ()))))
