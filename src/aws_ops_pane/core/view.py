"""Table view definitions and cell formatting (docs/specs/02-resource-graph.md §3.8)."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from aws_ops_pane.core.adapter import ColumnDef, ResourceAdapter
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.registry import AdapterRegistry
from aws_ops_pane.core.timefmt import fmt_dt, to_utc

SortDirection = Literal["asc", "desc"]
EMPTY_CELL = "-"


@dataclass(frozen=True, slots=True)
class ViewDef:
    id: str
    title: str
    """i18n key."""
    category: str
    """i18n key of the sidebar group."""
    row_type: str
    columns: tuple[ColumnDef, ...]
    default_sort: tuple[str, SortDirection] | None = None

    def column(self, key: str) -> ColumnDef | None:
        return next((col for col in self.columns if col.key == key), None)


def default_view(adapter: ResourceAdapter) -> ViewDef:
    has_name = any(col.key == "name" for col in adapter.columns)
    return ViewDef(
        id=adapter.type_id,
        title=adapter.title,
        category=adapter.category,
        row_type=adapter.type_id,
        columns=adapter.columns,
        default_sort=("name", "asc") if has_name else None,
    )


def default_views(registry: AdapterRegistry) -> tuple[ViewDef, ...]:
    return tuple(default_view(adapter) for adapter in registry.all())


def is_empty(value: object) -> bool:
    return value is None or value == "" or (isinstance(value, list | tuple) and not value)


def format_cell(value: object, *, separator: str = ", ") -> str:
    """Render a column value as text. Never truncates; the table does that."""
    if is_empty(value):
        return EMPTY_CELL
    if isinstance(value, bool):
        return t("value.yes") if value else t("value.no")
    if isinstance(value, datetime):
        return fmt_dt(value)
    if isinstance(value, list | tuple):
        return separator.join(format_cell(item) for item in value)
    return str(value)


def sort_key(value: object) -> tuple[int, float, str]:
    """Order numbers numerically, text case-insensitively, and empty values last."""
    if is_empty(value):
        return (2, 0.0, "")
    if isinstance(value, bool):
        return (0, float(value), "")
    if isinstance(value, int | float):
        return (0, float(value), "")
    if isinstance(value, datetime):
        return (0, to_utc(value).timestamp(), "")
    return (1, 0.0, format_cell(value).casefold())
