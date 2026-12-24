"""ec2.security-group (docs/specs/08-resource-catalog.md §3.2)."""

from collections.abc import Iterator, Sequence
from typing import Any

from aws_ops_pane.core.adapter import (
    ColumnDef,
    DetailTable,
    RelationDef,
    count_column,
    id_column,
    name_column,
    ref_column,
    tags_column,
)
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.ec2.common import Ec2Adapter

TYPE_ID = "ec2.security-group"
_INGRESS = "IpPermissions"
_EGRESS = "IpPermissionsEgress"
_ALL = "all"
_PROTOCOLS = {"-1": _ALL, "1": "icmp", "6": "tcp", "17": "udp", "58": "icmpv6"}
_PEERS = (
    ("IpRanges", "CidrIp"),
    ("Ipv6Ranges", "CidrIpv6"),
    ("PrefixListIds", "PrefixListId"),
    ("UserIdGroupPairs", "GroupId"),
)


_SET_LIKE_PATHS = tuple(
    path
    for side in (_INGRESS, _EGRESS)
    for path in (side, *(f"{side}[].{field}" for field, _id in _PEERS))
)


def _protocol(permission: dict[str, Any]) -> str:
    raw = str(permission.get("IpProtocol", "?"))
    return _PROTOCOLS.get(raw, raw)


def _ports(permission: dict[str, Any]) -> str:
    """``443``, ``8000-8080`` or ``all``; for ICMP the type and code."""
    first, last = permission.get("FromPort"), permission.get("ToPort")
    protocol = _protocol(permission)
    if first is None or first == -1 or protocol == _ALL:
        return _ALL
    if protocol in ("icmp", "icmpv6"):
        return f"type {first}" if last in (None, -1) else f"type {first} code {last}"
    if (first, last) == (0, 65535):
        return _ALL
    return str(first) if last in (None, first) else f"{first}-{last}"


def _peers(res: Resource, side: str) -> Iterator[tuple[dict[str, Any], dict[str, Any], str]]:
    """(permission, peer entry, peer id) for every source or destination."""
    for permission in res.raw.get(side) or []:
        for list_field, id_field in _PEERS:
            for peer in permission.get(list_field) or []:
                yield permission, peer, str(peer.get(id_field, "?"))


def _peer_label(res: Resource, graph: ResourceGraph, peer: dict[str, Any], peer_id: str) -> str:
    if "GroupId" not in peer:
        return peer_id
    name = graph.display_name(ResourceKey(TYPE_ID, peer_id))
    if name != peer_id:
        return f"{name} ({peer_id})"
    account = peer.get("UserId")
    return f"{account}/{peer_id}" if account and account != res.raw.get("OwnerId") else peer_id


def _rules(res: Resource, graph: ResourceGraph, side: str) -> tuple[tuple[str, ...], ...]:
    return tuple(
        (
            _protocol(permission),
            _ports(permission),
            _peer_label(res, graph, peer, peer_id),
            str(peer.get("Description") or ""),
        )
        for permission, peer, peer_id in _peers(res, side)
    )


def _referenced_groups(res: Resource, _graph: ResourceGraph) -> list[str]:
    """Other groups named in the rules. A rule about the group itself is not a relation."""
    return [
        peer_id
        for side in (_INGRESS, _EGRESS)
        for _permission, peer, peer_id in _peers(res, side)
        if "GroupId" in peer and peer_id != res.key.id
    ]


def _count_column(key: str, side: str) -> ColumnDef:
    return ColumnDef(
        key,
        f"col.{key}",
        lambda res, _graph: sum(1 for _ in _peers(res, side)),
        kind="number",
        min_width=4,
        max_width=8,
    )


@register
class SecurityGroupAdapter(Ec2Adapter):
    type_id = TYPE_ID
    operation = "describe_security_groups"
    result_key = "SecurityGroups"
    id_field = "GroupId"
    id_filter = "group-id"
    set_like_paths = _SET_LIKE_PATHS
    title = "view.ec2.security-group"
    category = "nav.network"
    columns = (
        name_column(),
        id_column("col.group_id"),
        ColumnDef("group_name", "col.group_name", "GroupName", priority=30, min_width=12),
        ref_column("vpc", "col.vpc", "vpc"),
        _count_column("ingress_count", _INGRESS),
        _count_column("egress_count", _EGRESS),
        ColumnDef("description", "col.description", "Description", priority=40, min_width=12),
        count_column(
            "eni_count",
            "col.eni_count",
            "network_interfaces",
            counted="ec2.network-interface",
            default=False,
        ),
        ColumnDef("owner", "col.owner", "OwnerId", default=False, max_width=12),
        tags_column(),
    )
    relations = (
        RelationDef("vpc", "ec2.vpc", "VpcId", reverse="security_groups"),
        RelationDef("referenced_groups", TYPE_ID, _referenced_groups, reverse="referencing_groups"),
    )

    def display_name(self, raw: dict[str, Any], tagged: str | None) -> str | None:
        return tagged or raw.get("GroupName")

    def detail_tables(self, res: Resource, graph: ResourceGraph) -> Sequence[DetailTable]:
        return tuple(
            DetailTable(
                title,
                ("col.protocol", "col.ports", peer, "col.description"),
                _rules(res, graph, side),
            )
            for title, peer, side in (
                ("detail.ingress", "col.source", _INGRESS),
                ("detail.egress", "col.destination", _EGRESS),
            )
        )
