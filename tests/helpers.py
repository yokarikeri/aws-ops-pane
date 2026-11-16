"""Builders used across tests."""

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

from aws_ops_pane.core.adapter import (
    ColumnDef,
    FetchContext,
    RelationDef,
    ResourceAdapter,
    id_column,
    name_column,
    ref_column,
)
from aws_ops_pane.core.graph import LoadState, LoadStatus, ResourceGraph
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.registry import AdapterRegistry

FETCHED_AT = datetime(2026, 11, 16, 2, 15, tzinfo=UTC)


def make_resource(
    type_id: str, rid: str, raw: dict[str, Any] | None = None, *, name: str | None = None
) -> Resource:
    return Resource(
        key=ResourceKey(type_id, rid),
        raw=raw or {},
        name=name,
        arn=None,
        tags={"Name": name} if name else {},
        fetched_at=FETCHED_AT,
    )


class FakeAdapter(ResourceAdapter):
    """An adapter that returns canned resources or raises a canned exception."""

    service = "fake"
    title = "view.ec2.vpc"
    category = "nav.network"
    items: Sequence[Resource] = ()
    error: Exception | None = None

    def fetch(self, ctx: FetchContext) -> Iterable[Resource]:
        if self.error is not None:
            raise self.error
        return list(self.items)


def fake_adapter(
    type_id: str,
    items: Sequence[Resource] = (),
    *,
    depends_on: tuple[str, ...] = (),
    relations: tuple[RelationDef, ...] = (),
    columns: tuple[ColumnDef, ...] | None = None,
    error: Exception | None = None,
    title: str = "view.ec2.vpc",
) -> type[FakeAdapter]:
    attrs = {
        "type_id": type_id,
        "items": items,
        "depends_on": depends_on,
        "relations": relations,
        "columns": columns or (name_column(), id_column("col.vpc_id")),
        "error": error,
        "title": title,
    }
    return type(f"Fake_{type_id.replace('.', '_').replace('-', '_')}", (FakeAdapter,), attrs)


def network_registry() -> AdapterRegistry:
    """Two fake types, ``t.vpc`` and ``t.subnet``, with a subnet -> vpc relation."""
    registry = AdapterRegistry()
    registry.register(
        fake_adapter(
            "t.vpc",
            columns=(
                name_column(),
                id_column("col.vpc_id"),
                ColumnDef("cidr", "col.cidr", "CidrBlock"),
            ),
            title="view.ec2.vpc",
        )
    )
    registry.register(
        fake_adapter(
            "t.subnet",
            relations=(RelationDef("vpc", "t.vpc", "VpcId", reverse="subnets"),),
            columns=(
                name_column(),
                id_column("col.subnet_id"),
                ref_column("vpc", "col.vpc", "vpc"),
                ColumnDef("cidr", "col.cidr", "CidrBlock"),
                ColumnDef("az", "col.az", "AvailabilityZone", default=False),
            ),
            title="view.ec2.subnet",
        )
    )
    return registry


def network_graph(registry: AdapterRegistry) -> ResourceGraph:
    """A small linked graph for ``network_registry``: 2 VPCs, 3 subnets."""
    graph = ResourceGraph()
    vpcs = [
        make_resource("t.vpc", "vpc-1", {"CidrBlock": "10.0.0.0/16"}, name="main"),
        make_resource("t.vpc", "vpc-2", {"CidrBlock": "10.1.0.0/16"}, name="dev"),
    ]
    subnets = [
        make_resource(
            "t.subnet",
            "subnet-a",
            {"VpcId": "vpc-1", "CidrBlock": "10.0.1.0/24", "AvailabilityZone": "apne1-az1"},
            name="public-a",
        ),
        make_resource(
            "t.subnet",
            "subnet-b",
            {"VpcId": "vpc-1", "CidrBlock": "10.0.2.0/24", "AvailabilityZone": "apne1-az2"},
            name="private-b",
        ),
        make_resource(
            "t.subnet",
            "subnet-c",
            {"VpcId": "vpc-2", "CidrBlock": "10.1.1.0/24", "AvailabilityZone": "apne1-az1"},
            name="dev-c",
        ),
    ]
    graph.add("t.vpc", vpcs)
    graph.add("t.subnet", subnets)
    graph.set_status("t.vpc", LoadStatus(LoadState.OK, count=2, fetched_at=FETCHED_AT))
    graph.set_status("t.subnet", LoadStatus(LoadState.OK, count=3, fetched_at=FETCHED_AT))
    graph.link(registry.relations_for)
    return graph
