"""Sidebar: resource types grouped by category, with count or load state (TUI-13)."""

from collections.abc import Sequence

from rich.cells import cell_len
from textual.widgets import OptionList
from textual.widgets.option_list import Option

from aws_ops_pane.core.graph import LoadState, LoadStatus
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.view import ViewDef

_STATE_MARK = {
    LoadState.PENDING: "·",
    LoadState.LOADING: "…",
    LoadState.DENIED: "⚠",
    LoadState.ERROR: "✗",
}
_INNER_WIDTH = 22
_CATEGORY_PREFIX = "category:"


def status_mark(status: LoadStatus) -> str:
    if status.state is LoadState.OK:
        return str(status.count)
    return _STATE_MARK[status.state]


def entry_text(title: str, status: LoadStatus) -> str:
    left = f"  {title}"
    right = status_mark(status)
    gap = max(1, _INNER_WIDTH - cell_len(left) - cell_len(right))
    return f"{left}{' ' * gap}{right}"


class Sidebar(OptionList):
    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id, markup=False)
        self._views: dict[str, ViewDef] = {}
        self._status: dict[str, LoadStatus] = {}

    def set_views(self, views: Sequence[ViewDef]) -> None:
        self._views = {view.id: view for view in views}
        self._rebuild()

    def set_status(self, type_id: str, status: LoadStatus) -> None:
        """Update every view whose rows are of this type."""
        self._status[type_id] = status
        for view in self._views.values():
            if view.row_type == type_id:
                self.replace_option_prompt(view.id, entry_text(t(view.title), status))

    def reset_status(self) -> None:
        self._status = {}
        self._rebuild()

    def status(self, type_id: str) -> LoadStatus:
        return self._status.get(type_id, LoadStatus())

    def _rebuild(self) -> None:
        highlighted = self.highlighted
        options: list[Option] = []
        seen: set[str] = set()
        for view in self._views.values():
            if view.category not in seen:
                seen.add(view.category)
                options.append(
                    Option(t(view.category), id=_CATEGORY_PREFIX + view.category, disabled=True)
                )
            options.append(
                Option(entry_text(t(view.title), self.status(view.row_type)), id=view.id)
            )
        self.clear_options()
        self.add_options(options)
        if highlighted is not None and highlighted < self.option_count:
            self.highlighted = highlighted
