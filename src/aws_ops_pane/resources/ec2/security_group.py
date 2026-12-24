"""ec2.security-group (docs/specs/08-resource-catalog.md §3.2)."""

from collections.abc import Sequence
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
from aws_ops_pane.resources.ec2.rules import (
    EGRESS,
    INGRESS,
    PEERS,
    TYPE_ID,
    SecurityGroupMutator,
    peer_text,
    peers,
    ports_text,
    protocol_text,
)

_SET_LIKE_PATHS = tuple(
    path
    for side in (INGRESS, EGRESS)
    for path in (side, *(f"{side}[].{field}" for field, _id in PEERS))
)


def _peer_label(res: Resource, graph: ResourceGraph, peer: dict[str, Any], peer_id: str) -> str:
    if "GroupId" not in peer:
        return peer_id
    name = graph.display_name(ResourceKey(TYPE_ID, peer_id))
    if name != peer_id:
        return f"{name} ({peer_id})"
    return peer_text(res, peer, peer_id)


def _rules(res: Resource, graph: ResourceGraph, side: str) -> tuple[tuple[str, ...], ...]:
    return tuple(
        (
            protocol_text(permission),
            ports_text(permission),
            _peer_label(res, graph, peer, peer_id),
            str(peer.get("Description") or ""),
        )
        for permission, _list, peer, peer_id in peers(res, side)
    )


def _referenced_groups(res: Resource, _graph: ResourceGraph) -> list[str]:
    """Other groups named in the rules. A rule about the group itself is not a relation."""
    return [
        peer_id
        for side in (INGRESS, EGRESS)
        for _permission, _list, peer, peer_id in peers(res, side)
        if "GroupId" in peer and peer_id != res.key.id
    ]


def _count_column(key: str, side: str) -> ColumnDef:
    return ColumnDef(
        key,
        f"col.{key}",
        lambda res, _graph: sum(1 for _ in peers(res, side)),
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
    mutator = SecurityGroupMutator()
    columns = (
        name_column(),
        id_column("col.group_id"),
        ColumnDef("group_name", "col.group_name", "GroupName", priority=30, min_width=12),
        ref_column("vpc", "col.vpc", "vpc"),
        _count_column("ingress_count", INGRESS),
        _count_column("egress_count", EGRESS),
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
                ("detail.ingress", "col.source", INGRESS),
                ("detail.egress", "col.destination", EGRESS),
            )
        )
