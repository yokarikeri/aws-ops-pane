from aws_ops_pane.core.adapter import ColumnDef, RelationDef
from aws_ops_pane.core.graph import LoadState, ResourceGraph
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.registry import AdapterRegistry
from aws_ops_pane.core.view import default_views, format_cell, sort_key
from tests.helpers import fake_adapter, make_resource, network_graph, network_registry


def test_lookup_by_key_and_type() -> None:  # RES-01
    graph = network_graph(network_registry())
    assert graph.get(ResourceKey("t.vpc", "vpc-1")) is not None
    assert graph.get(ResourceKey("t.vpc", "nope")) is None
    assert [r.key.id for r in graph.resources("t.subnet")] == ["subnet-a", "subnet-b", "subnet-c"]
    assert graph.resources("t.unknown") == ()
    assert graph.total() == 5


def test_relations_are_bidirectional() -> None:  # RES-04
    graph = network_graph(network_registry())
    forward = graph.refs(ResourceKey("t.subnet", "subnet-a"))
    assert [ref.key.id for ref in forward["vpc"]] == ["vpc-1"]
    reverse = graph.refs(ResourceKey("t.vpc", "vpc-1"))
    assert sorted(ref.key.id for ref in reverse["subnets"]) == ["subnet-a", "subnet-b"]
    assert all(ref.resolved for ref in reverse["subnets"])


def test_unresolved_reference_is_kept() -> None:  # RES-05
    registry = network_registry()
    graph = ResourceGraph()
    graph.add("t.subnet", [make_resource("t.subnet", "subnet-x", {"VpcId": "vpc-gone"})])
    graph.link(registry.relations_for)
    (ref,) = graph.refs(ResourceKey("t.subnet", "subnet-x"))["vpc"]
    assert ref.key == ResourceKey("t.vpc", "vpc-gone")
    assert ref.resolved is False
    assert graph.display_name(ref.key) == "vpc-gone"


def test_relation_to_unregistered_type_is_unresolved() -> None:  # RES-05
    registry = AdapterRegistry()
    registry.register(
        fake_adapter(
            "t.rt", relations=(RelationDef("gw", "t.not-registered", "GatewayId", reverse="rts"),)
        )
    )
    graph = ResourceGraph()
    graph.add("t.rt", [make_resource("t.rt", "rtb-1", {"GatewayId": "igw-1"})])
    graph.link(registry.relations_for)
    (ref,) = graph.refs(ResourceKey("t.rt", "rtb-1"))["gw"]
    assert not ref.resolved


def test_jmespath_list_and_function_extraction() -> None:  # RES-03
    def by_function(res: Resource, graph: ResourceGraph) -> list[str]:
        return [r.key.id for r in graph.resources("t.vpc") if r.name == res.raw["VpcName"]]

    registry = AdapterRegistry()
    registry.register(fake_adapter("t.vpc"))
    registry.register(
        fake_adapter(
            "t.thing",
            relations=(
                RelationDef("vpcs", "t.vpc", "Links[].VpcId", reverse="things"),
                RelationDef("named_vpc", "t.vpc", by_function, reverse="named_things"),
            ),
        )
    )
    graph = ResourceGraph()
    graph.add(
        "t.vpc", [make_resource("t.vpc", "vpc-1", name="main"), make_resource("t.vpc", "vpc-2")]
    )
    raw = {
        "Links": [{"VpcId": "vpc-1"}, {"VpcId": "vpc-2"}, {"VpcId": "vpc-1"}, {}],
        "VpcName": "main",
    }
    graph.add("t.thing", [make_resource("t.thing", "x", raw)])
    graph.link(registry.relations_for)
    refs = graph.refs(ResourceKey("t.thing", "x"))
    assert [ref.key.id for ref in refs["vpcs"]] == ["vpc-1", "vpc-2"]  # deduplicated, ordered
    assert [ref.key.id for ref in refs["named_vpc"]] == ["vpc-1"]
    assert graph.refs(ResourceKey("t.vpc", "vpc-1"))["named_things"][0].key.id == "x"


def test_missing_relation_value_yields_no_refs() -> None:  # RES-03
    registry = network_registry()
    graph = ResourceGraph()
    graph.add("t.subnet", [make_resource("t.subnet", "subnet-x", {})])
    graph.link(registry.relations_for)
    assert graph.refs(ResourceKey("t.subnet", "subnet-x")) == {}


def test_status_defaults_to_pending() -> None:  # RES-07
    assert ResourceGraph().status("t.any").state is LoadState.PENDING


def test_ref_column_and_jmespath_column() -> None:  # RES-03, RES-12
    registry = network_registry()
    graph = network_graph(registry)
    adapter = registry.get("t.subnet")
    assert adapter is not None
    columns = {col.key: col for col in adapter.columns}
    subnet = graph.get(ResourceKey("t.subnet", "subnet-a"))
    assert subnet is not None
    assert columns["vpc"].evaluate(subnet, graph) == "main"
    assert columns["cidr"].evaluate(subnet, graph) == "10.0.1.0/24"
    assert columns["name"].evaluate(subnet, graph) == "public-a"


def test_registering_a_type_twice_fails() -> None:  # RES-02
    registry = AdapterRegistry()
    adapter = fake_adapter("t.dup")
    registry.register(adapter)
    try:
        registry.register(adapter)
    except ValueError as exc:
        assert "already registered" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_default_views_follow_registration() -> None:  # RES-02
    views = default_views(network_registry())
    assert [view.id for view in views] == ["t.vpc", "t.subnet"]
    assert views[0].default_sort == ("name", "asc")
    assert views[1].column("vpc") is not None
    assert views[1].column("nope") is None


def test_format_cell() -> None:
    assert format_cell(None) == "-"
    assert format_cell([]) == "-"
    assert format_cell(True) == "yes"
    assert format_cell(["a", "b"]) == "a, b"
    assert format_cell(["a", "b"], separator="\n") == "a\nb"
    assert format_cell(42) == "42"


def test_sort_key_orders_numbers_text_and_empty() -> None:  # TUI-02
    values: list[object] = ["b", None, 10, "A", 9, ""]
    assert sorted(values, key=sort_key) == [9, 10, "A", "b", None, ""]


def test_column_definition_defaults() -> None:
    column = ColumnDef("k", "col.name", "Field")
    assert column.default and column.truncate == "end"


def test_patched_graph_equals_a_full_reload() -> None:  # RES-10
    registry = network_registry()
    graph = network_graph(registry)
    moved = make_resource("t.subnet", "subnet-a", {"VpcId": "vpc-2"}, name="moved")
    added = make_resource("t.subnet", "subnet-d", {"VpcId": "vpc-1"})
    removed = ResourceKey("t.subnet", "subnet-b")
    patched = graph.patched([moved.key, removed], [moved, added], registry.relations_for)

    vpcs = {rid: ResourceKey("t.vpc", rid) for rid in ("vpc-1", "vpc-2")}

    def subnets(source: ResourceGraph, vpc: str) -> set[str]:
        return {ref.key.id for ref in source.refs(vpcs[vpc]).get("subnets", ())}

    assert subnets(patched, "vpc-1") == {"subnet-d"}
    assert subnets(patched, "vpc-2") == {"subnet-a", "subnet-c"}
    assert patched.get(removed) is None
    assert patched.status("t.subnet").count == 3
    # The graph on the screen is untouched.
    assert subnets(graph, "vpc-1") == {"subnet-a", "subnet-b"}
    assert graph.display_name(moved.key) == "public-a"


def test_patched_marks_references_to_a_deleted_resource() -> None:  # RES-05, RES-10
    registry = network_registry()
    patched = network_graph(registry).patched(
        [ResourceKey("t.vpc", "vpc-1")], [], registry.relations_for
    )
    (ref,) = patched.refs(ResourceKey("t.subnet", "subnet-a"))["vpc"]
    assert ref.resolved is False
