import threading

import pytest
from botocore.exceptions import ClientError, UnauthorizedSSOTokenError

from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.context import AwsContext
from aws_ops_pane.aws.fetcher import load_graph, plan_stages
from aws_ops_pane.core.adapter import FetchContext, RelationDef, ResourceAdapter
from aws_ops_pane.core.errors import AuthExpiredError, LoadCancelledError
from aws_ops_pane.core.graph import LoadState, LoadStatus
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.registry import AdapterRegistry
from tests.conftest import TEST_REGION
from tests.helpers import fake_adapter, make_resource

CONTEXT = AwsContext("test", TEST_REGION, "123456789012", "arn:aws:iam::123456789012:user/test")


def _clients() -> ClientFactory:
    return ClientFactory(None, TEST_REGION)


def _registry(*adapters: type[ResourceAdapter]) -> AdapterRegistry:
    registry = AdapterRegistry()
    for adapter in adapters:
        registry.register(adapter)
    return registry


def _denied() -> ClientError:
    return ClientError({"Error": {"Code": "UnauthorizedOperation", "Message": "no"}}, "DescribeB")


def test_stages_respect_dependencies() -> None:  # RES-06
    registry = _registry(
        fake_adapter("t.c", depends_on=("t.b",)),
        fake_adapter("t.a"),
        fake_adapter("t.b", depends_on=("t.a",)),
        fake_adapter("t.d"),
    )
    stages = [[a.type_id for a in stage] for stage in plan_stages(registry.all())]
    assert stages == [["t.a", "t.d"], ["t.b"], ["t.c"]]


def test_unknown_dependency_and_cycle_are_rejected() -> None:  # RES-06
    with pytest.raises(ValueError, match="unregistered"):
        plan_stages(_registry(fake_adapter("t.a", depends_on=("t.missing",))).all())
    cyclic = _registry(
        fake_adapter("t.a", depends_on=("t.b",)), fake_adapter("t.b", depends_on=("t.a",))
    )
    with pytest.raises(ValueError, match="cycle"):
        plan_stages(cyclic.all())


def test_load_links_and_reports_status() -> None:  # RES-06, RES-04
    registry = _registry(
        fake_adapter("t.vpc", [make_resource("t.vpc", "vpc-1", name="main")]),
        fake_adapter(
            "t.subnet",
            [make_resource("t.subnet", "subnet-a", {"VpcId": "vpc-1"})],
            relations=(RelationDef("vpc", "t.vpc", "VpcId", reverse="subnets"),),
        ),
    )
    events: list[tuple[str, LoadState]] = []
    graph = load_graph(
        registry,
        _clients(),
        CONTEXT,
        on_status=lambda type_id, status: events.append((type_id, status.state)),
    )
    assert graph.status("t.vpc") == LoadStatus(
        LoadState.OK, count=1, fetched_at=graph.status("t.vpc").fetched_at
    )
    assert graph.status("t.vpc").fetched_at is not None
    assert graph.refs(ResourceKey("t.vpc", "vpc-1"))["subnets"][0].key.id == "subnet-a"
    assert ("t.vpc", LoadState.LOADING) in events and ("t.vpc", LoadState.OK) in events
    assert events.index(("t.subnet", LoadState.LOADING)) < events.index(("t.subnet", LoadState.OK))


def test_failures_are_isolated_per_type() -> None:  # RES-07
    registry = _registry(
        fake_adapter("t.a", [make_resource("t.a", "a-1")]),
        fake_adapter("t.b", error=_denied()),
        fake_adapter("t.c", error=RuntimeError("boom")),
    )
    graph = load_graph(registry, _clients(), CONTEXT)
    assert graph.status("t.a").state is LoadState.OK
    denied = graph.status("t.b")
    assert denied.state is LoadState.DENIED
    assert denied.message == "Access denied: fake:DescribeB"
    failed = graph.status("t.c")
    assert failed.state is LoadState.ERROR and "boom" in failed.message
    assert len(graph.resources("t.a")) == 1


def test_dependents_of_a_failed_type_are_skipped() -> None:  # RES-06, RES-07
    registry = _registry(
        fake_adapter("t.a", error=_denied()),
        fake_adapter("t.b", [make_resource("t.b", "b-1")], depends_on=("t.a",)),
        fake_adapter("t.c", [make_resource("t.c", "c-1")], depends_on=("t.b",)),
    )
    graph = load_graph(registry, _clients(), CONTEXT)
    assert graph.status("t.b").state is LoadState.ERROR
    assert "t.a" in graph.status("t.b").message
    assert graph.status("t.c").state is LoadState.ERROR
    assert graph.resources("t.b") == ()


def test_dependent_sees_loaded_resources() -> None:  # RES-06
    seen: list[str] = []

    class Child(ResourceAdapter):
        type_id = "t.child"
        service = "fake"
        title = "view.ec2.subnet"
        category = "nav.network"
        depends_on = ("t.parent",)
        columns = ()

        def fetch(self, ctx: FetchContext) -> list[Resource]:
            seen.extend(parent.key.id for parent in ctx.loaded("t.parent"))
            assert ctx.region == TEST_REGION and ctx.account_id == "123456789012"
            return [make_resource("t.child", f"child-of-{pid}") for pid in seen]

    registry = _registry(fake_adapter("t.parent", [make_resource("t.parent", "p-1")]), Child)
    graph = load_graph(registry, _clients(), CONTEXT)
    assert seen == ["p-1"]
    assert graph.resources("t.child")[0].key.id == "child-of-p-1"


def test_expired_session_aborts_the_load() -> None:  # CTX-06
    registry = _registry(
        fake_adapter("t.a", [make_resource("t.a", "a-1")]),
        fake_adapter("t.b", error=UnauthorizedSSOTokenError()),
    )
    with pytest.raises(AuthExpiredError):
        load_graph(registry, _clients(), CONTEXT)


def test_cancellation() -> None:  # CTX-08
    registry = _registry(fake_adapter("t.a", [make_resource("t.a", "a-1")]))
    with pytest.raises(LoadCancelledError):
        load_graph(registry, _clients(), CONTEXT, is_cancelled=lambda: True)


def test_types_in_a_stage_run_in_parallel() -> None:  # RES-06
    barrier = threading.Barrier(3, timeout=5)

    def make(type_id: str) -> type[ResourceAdapter]:
        class Waiting(ResourceAdapter):
            service = "fake"
            title = "view.ec2.vpc"
            category = "nav.network"
            columns = ()

            def fetch(self, ctx: FetchContext) -> list[Resource]:
                barrier.wait()  # only passes if all three run at the same time
                return []

        Waiting.type_id = type_id
        return Waiting

    registry = _registry(make("t.a"), make("t.b"), make("t.c"))
    graph = load_graph(registry, _clients(), CONTEXT, max_workers=3)
    assert all(graph.status(t).state is LoadState.OK for t in ("t.a", "t.b", "t.c"))
