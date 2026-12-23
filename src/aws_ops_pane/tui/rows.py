"""Table rows: building, filtering and sorting (docs/specs/03-tui-ux.md §3.4)."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass

from aws_ops_pane.core.adapter import ColumnDef
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import ResourceKey
from aws_ops_pane.core.view import SortDirection, ViewDef, format_cell, is_empty, sort_key


@dataclass(frozen=True, slots=True)
class Row:
    key: ResourceKey
    values: tuple[object, ...]
    """Raw column values, used for sorting."""
    cells: tuple[str, ...]
    """Formatted, untruncated text, used for display, search and copy."""
    haystack: str


def visible_columns(view: ViewDef, chosen: Collection[str] | None = None) -> tuple[ColumnDef, ...]:
    """The chosen columns in definition order, or the default ones if none of them exists."""
    picked = tuple(column for column in view.columns if chosen and column.key in chosen)
    return picked or tuple(column for column in view.columns if column.default)


def build_rows(
    view: ViewDef,
    graph: ResourceGraph,
    columns: Sequence[ColumnDef],
    only: frozenset[ResourceKey] | None = None,
) -> list[Row]:
    """One row per resource of the view's type, optionally restricted to ``only``."""
    rows: list[Row] = []
    for res in graph.resources(view.row_type):
        if only is not None and res.key not in only:
            continue
        values = tuple(column.evaluate(res, graph) for column in columns)
        cells = tuple(format_cell(value) for value in values)
        # Search covers what is shown plus id, name and tag values (TUI-04).
        searchable = [*cells, res.key.id, res.name or "", *res.tags.values()]
        rows.append(Row(res.key, values, cells, "\n".join(searchable).casefold()))
    return rows


def filter_rows(rows: Sequence[Row], text: str) -> list[Row]:
    """Keep rows containing every whitespace-separated term, ignoring case."""
    terms = text.casefold().split()
    if not terms:
        return list(rows)
    return [row for row in rows if all(term in row.haystack for term in terms)]


def sort_rows(
    rows: Sequence[Row],
    columns: Sequence[ColumnDef],
    sort: tuple[str, SortDirection] | None,
) -> list[Row]:
    """Sort by a column. Empty values stay at the bottom in both directions."""
    if sort is None:
        return list(rows)
    key, direction = sort
    index = next((i for i, column in enumerate(columns) if column.key == key), None)
    if index is None:
        return list(rows)
    filled = [row for row in rows if not is_empty(row.values[index])]
    empty = [row for row in rows if is_empty(row.values[index])]
    filled.sort(key=lambda row: sort_key(row.values[index]), reverse=direction == "desc")
    return [*filled, *empty]
