"""The main table. Truncation is done here, not left to DataTable (TUI-03)."""

from collections.abc import Sequence
from typing import ClassVar

from rich.cells import cell_len
from rich.text import Text
from textual.binding import Binding, BindingType
from textual.widgets import DataTable

from aws_ops_pane.core.adapter import ColumnDef
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import ResourceKey
from aws_ops_pane.core.view import SortDirection
from aws_ops_pane.tui.rows import Row
from aws_ops_pane.tui.widths import WidthSpec, fit, truncate

_SORT_MARK: dict[SortDirection, str] = {"asc": " ▲", "desc": " ▼"}
_SCROLLBAR = 2
_SHORT_HEADER = 12
_RIGHT_ALIGNED = frozenset({"number"})


def _floor(column: ColumnDef, header_width: int) -> int:
    """The narrowest a column may get. A short header is kept readable in full."""
    floor = min(column.min_width, column.max_width)
    return max(floor, header_width) if header_width <= _SHORT_HEADER else floor


class ResourceTable(DataTable[Text]):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("j", "cursor_down", "action.down", show=False),
        Binding("k", "cursor_up", "action.up", show=False),
        Binding("g", "scroll_top", "action.top", show=False),
        Binding("G", "scroll_bottom", "action.bottom", show=False),
    ]

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id, cursor_type="row", zebra_stripes=True, cell_padding=1)
        self._keys: list[ResourceKey] = []
        self.hidden_columns = 0
        """How many columns the last ``show`` left out for lack of space."""

    def show(
        self,
        columns: Sequence[ColumnDef],
        rows: Sequence[Row],
        sort: tuple[str, SortDirection] | None,
        available_width: int,
        cursor: ResourceKey | None,
    ) -> None:
        """Replace the content, fitting columns into ``available_width`` cells."""
        headers = [
            t(column.label) + (_SORT_MARK[sort[1]] if sort and sort[0] == column.key else "")
            for column in columns
        ]
        specs = [
            WidthSpec(
                natural=max(
                    [cell_len(headers[index]), *(cell_len(row.cells[index]) for row in rows)]
                ),
                min_width=_floor(column, cell_len(headers[index])),
                max_width=max(column.max_width, cell_len(headers[index])),
                priority=column.priority,
            )
            for index, column in enumerate(columns)
        ]
        sorted_by = sort[0] if sort else None
        widths = fit(
            specs,
            available_width - _SCROLLBAR,
            padding=2 * self.cell_padding,
            keep={i for i, column in enumerate(columns) if i == 0 or column.key == sorted_by},
        )
        self.hidden_columns = widths.count(None)

        self.clear(columns=True)
        self.fixed_columns = 1 if columns else 0
        for column, header, width in zip(columns, headers, widths, strict=True):
            if width is not None:
                self.add_column(truncate(header, width), width=width, key=column.key)
        self._keys = [row.key for row in rows]
        for row in rows:
            cells = [
                Text(
                    truncate(cell, width, column.truncate),
                    justify="right" if column.kind in _RIGHT_ALIGNED else "left",
                    no_wrap=True,
                )
                for cell, width, column in zip(row.cells, widths, columns, strict=True)
                if width is not None
            ]
            self.add_row(*cells, key=row.key.id)
        if cursor is not None and cursor in self._keys:
            self.move_cursor(row=self._keys.index(cursor), animate=False)

    @property
    def current_key(self) -> ResourceKey | None:
        if 0 <= self.cursor_row < len(self._keys):
            return self._keys[self.cursor_row]
        return None

    def key_at(self, row_index: int) -> ResourceKey | None:
        return self._keys[row_index] if 0 <= row_index < len(self._keys) else None
