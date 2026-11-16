from datetime import UTC, datetime

from aws_ops_pane.core.adapter import ColumnDef
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import ResourceKey
from aws_ops_pane.core.view import ViewDef, default_views
from aws_ops_pane.tui.nav import NavStack, RelatedFilter, ViewState
from aws_ops_pane.tui.rows import Row, build_rows, filter_rows, sort_rows, visible_columns
from tests.helpers import make_resource, network_graph, network_registry

REGISTRY = network_registry()
GRAPH = network_graph(REGISTRY)
VPC_VIEW, SUBNET_VIEW = default_views(REGISTRY)
SUBNET_COLUMNS = visible_columns(SUBNET_VIEW)


def _ids(rows: list[Row]) -> list[str]:
    return [row.key.id for row in rows]


def test_only_default_columns_are_visible() -> None:  # TUI-02
    assert [column.key for column in SUBNET_COLUMNS] == ["name", "id", "vpc", "cidr"]


def test_rows_have_untruncated_cells() -> None:  # TUI-02
    rows = build_rows(SUBNET_VIEW, GRAPH, SUBNET_COLUMNS)
    assert _ids(rows) == ["subnet-a", "subnet-b", "subnet-c"]
    assert rows[0].cells == ("public-a", "subnet-a", "main", "10.0.1.0/24")


def test_rows_restricted_to_related_keys() -> None:  # TUI-06
    only = frozenset({ResourceKey("t.subnet", "subnet-b")})
    assert _ids(build_rows(SUBNET_VIEW, GRAPH, SUBNET_COLUMNS, only)) == ["subnet-b"]


def test_filter_is_case_insensitive_and_and_combined() -> None:  # TUI-04
    rows = build_rows(SUBNET_VIEW, GRAPH, SUBNET_COLUMNS)
    assert _ids(filter_rows(rows, "PUBLIC")) == ["subnet-a"]
    assert _ids(filter_rows(rows, "main 10.0.2")) == ["subnet-b"]
    assert _ids(filter_rows(rows, "main dev")) == []
    assert _ids(filter_rows(rows, "   ")) == ["subnet-a", "subnet-b", "subnet-c"]


def test_filter_searches_id_and_tags_even_when_not_shown() -> None:  # TUI-04
    name_only = tuple(column for column in SUBNET_COLUMNS if column.key == "name")
    rows = build_rows(SUBNET_VIEW, GRAPH, name_only)
    assert _ids(filter_rows(rows, "subnet-c")) == ["subnet-c"]  # the id column is hidden
    assert _ids(filter_rows(rows, "apne1-az1")) == []  # hidden non-id columns are not searched


def test_sort_ascending_descending_and_empty_last() -> None:  # TUI-02
    rows = build_rows(SUBNET_VIEW, GRAPH, SUBNET_COLUMNS)
    assert _ids(sort_rows(rows, SUBNET_COLUMNS, ("name", "asc"))) == [
        "subnet-c",
        "subnet-b",
        "subnet-a",
    ]
    assert _ids(sort_rows(rows, SUBNET_COLUMNS, ("name", "desc"))) == [
        "subnet-a",
        "subnet-b",
        "subnet-c",
    ]
    assert _ids(sort_rows(rows, SUBNET_COLUMNS, None)) == ["subnet-a", "subnet-b", "subnet-c"]
    assert _ids(sort_rows(rows, SUBNET_COLUMNS, ("unknown", "asc"))) == _ids(rows)


def test_sort_uses_raw_values_not_text() -> None:  # TUI-02
    numbers = ColumnDef("n", "col.name", "N", kind="number")
    when = ColumnDef("t", "col.name", "T", kind="datetime")
    columns = (numbers, when)
    graph = ResourceGraph()
    graph.add(
        "t.x",
        [
            make_resource("t.x", "a", {"N": 9, "T": datetime(2026, 1, 2, tzinfo=UTC)}),
            make_resource("t.x", "b", {"N": 10, "T": datetime(2026, 1, 1, tzinfo=UTC)}),
            make_resource("t.x", "c", {}),
        ],
    )
    view = ViewDef("t.x", "view.ec2.vpc", "nav.network", "t.x", columns)
    rows = build_rows(view, graph, columns)
    assert _ids(sort_rows(rows, columns, ("n", "asc"))) == ["a", "b", "c"]  # 9 < 10, not "10" < "9"
    assert _ids(sort_rows(rows, columns, ("n", "desc"))) == ["b", "a", "c"]  # empty stays last
    assert _ids(sort_rows(rows, columns, ("t", "asc"))) == ["b", "a", "c"]


def test_nav_stack_push_pop_restores_state() -> None:  # TUI-07
    nav = NavStack()
    assert nav.current is None and nav.depth == 0 and nav.pop() is None
    root = ViewState("t.subnet", filter_text="pub", sort=("name", "asc"))
    nav.reset(root)
    with_cursor = ViewState(
        "t.subnet",
        filter_text="pub",
        sort=("name", "asc"),
        cursor=ResourceKey("t.subnet", "subnet-a"),
    )
    nav.replace_current(with_cursor)
    related = RelatedFilter(
        ResourceKey("t.subnet", "subnet-a"),
        "public-a",
        "vpc",
        frozenset({ResourceKey("t.vpc", "vpc-1")}),
    )
    nav.push(ViewState("t.vpc", related=related))
    assert nav.depth == 2 and nav.current is not None and nav.current.view_id == "t.vpc"
    assert nav.pop() == with_cursor  # back to the same filter, sort and cursor
    assert nav.pop() is None and nav.current == with_cursor  # the root stays
    assert [state.view_id for state in nav.states()] == ["t.subnet"]


def test_nav_reset_discards_history() -> None:  # TUI-07
    nav = NavStack()
    nav.reset(ViewState("t.subnet"))
    nav.push(ViewState("t.vpc"))
    nav.reset(ViewState("t.vpc"))
    assert nav.depth == 1
    nav.clear()
    assert nav.current is None
