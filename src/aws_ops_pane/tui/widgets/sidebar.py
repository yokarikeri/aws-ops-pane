"""Sidebar: resource types grouped by category, with count or load state (TUI-13)."""

from collections.abc import Iterable, Sequence
from typing import ClassVar

from rich.cells import cell_len
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.widgets import Input
from textual.widgets.option_list import Option

from aws_ops_pane.core.graph import LoadState, LoadStatus
from aws_ops_pane.core.i18n import english, t
from aws_ops_pane.core.view import ViewDef
from aws_ops_pane.tui.widgets.panes import RowList
from aws_ops_pane.tui.widths import truncate

_STATE_MARK = {
    LoadState.PENDING: "·",
    LoadState.LOADING: "…",
    LoadState.DENIED: "⚠",
    LoadState.ERROR: "✗",
}
_MIN_INNER, _MAX_INNER = 22, 26
_FRAME = 4
"""Border, scrollbar and padding around the text."""
_INDENT = "  "
_MARK_WIDTH = 4
"""A space and up to three digits."""
_CATEGORY_PREFIX = "category:"


def status_mark(status: LoadStatus) -> str:
    if status.state is LoadState.OK:
        return str(status.count)
    return _STATE_MARK[status.state]


def inner_width(titles: Iterable[str]) -> int:
    """Cells per entry: enough for the longest title, within limits."""
    longest = max((cell_len(title) for title in titles), default=0)
    return min(max(longest + len(_INDENT) + _MARK_WIDTH, _MIN_INNER), _MAX_INNER)


def entry_text(title: str, status: LoadStatus, width: int = _MIN_INNER) -> str:
    """One line of exactly ``width`` cells; a long title is truncated, the mark never."""
    right = status_mark(status)
    left = _INDENT + truncate(title, width - len(_INDENT) - 1 - cell_len(right))
    gap = width - cell_len(left) - cell_len(right)
    return f"{left}{' ' * gap}{right}"


class Sidebar(RowList):
    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id, markup=False)
        self._views: dict[str, ViewDef] = {}
        self._status: dict[str, LoadStatus] = {}
        self._inner = _MIN_INNER
        self._terms: list[str] = []

    def set_views(self, views: Sequence[ViewDef]) -> None:
        self._views = {view.id: view for view in views}
        self._inner = inner_width(t(view.title) for view in views)
        self.styles.width = self._inner + _FRAME
        self._rebuild()

    def set_status(self, type_id: str, status: LoadStatus) -> None:
        """Update every view whose rows are of this type."""
        self._status[type_id] = status
        for view in self._views.values():
            if view.row_type == type_id and self._matches(view):
                self.replace_option_prompt(view.id, entry_text(t(view.title), status, self._inner))

    def reset_status(self) -> None:
        self._status = {}
        self._rebuild()

    def status(self, type_id: str) -> LoadStatus:
        return self._status.get(type_id, LoadStatus())

    def narrow(self, text: str) -> None:
        """Show only the views that match every word of ``text`` (TUI-20)."""
        self._terms = text.casefold().split()
        self._rebuild()

    def mark(self, view_id: str) -> None:
        """Highlight a view, unless the user is choosing among the filtered ones."""
        if not self._terms:
            self.highlighted = self.get_option_index(view_id)

    def _matches(self, view: ViewDef) -> bool:
        names = (view.title, view.category)
        text = "\n".join((view.id, *map(t, names), *map(english, names))).casefold()
        return all(term in text for term in self._terms)

    def _rebuild(self) -> None:
        previous = self.highlighted_option
        options: list[Option] = []
        seen: set[str] = set()
        for view in (view for view in self._views.values() if self._matches(view)):
            if view.category not in seen:
                seen.add(view.category)
                options.append(
                    Option(t(view.category), id=_CATEGORY_PREFIX + view.category, disabled=True)
                )
            options.append(
                Option(
                    entry_text(t(view.title), self.status(view.row_type), self._inner), id=view.id
                )
            )
        self.clear_options()
        self.add_options(options or [Option(t("picker.empty"), disabled=True)])
        shown = [option.id for option in options]
        if previous is not None and previous.id in shown:
            self.highlighted = shown.index(previous.id)
        elif self._terms and options:
            self.highlighted = 1  # below the first category


class _FilterInput(Input):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("down,ctrl+j", "move('down')", "action.down", show=False),
        Binding("up,ctrl+k", "move('up')", "action.up", show=False),
    ]

    async def action_move(self, direction: str) -> None:
        await self.screen.query_one(Sidebar).run_action(f"cursor_{direction}")


class SidebarPane(Vertical):
    """The sidebar and the input that narrows it, which shows only while in use (TUI-20)."""

    def compose(self) -> ComposeResult:
        yield _FilterInput(id="sidebar-filter")
        yield Sidebar(id="sidebar")

    @property
    def _input(self) -> Input:
        return self.query_one("#sidebar-filter", Input)

    @property
    def filtering(self) -> bool:
        return self._input.has_class("active")

    def start_filter(self) -> None:
        self._input.placeholder = t("picker.placeholder")
        self._input.add_class("active")
        self._input.focus()

    def clear_filter(self) -> None:
        self._input.remove_class("active")
        self._input.value = ""
        self.query_one(Sidebar).narrow("")

    def on_input_changed(self, event: Input.Changed) -> None:
        event.stop()
        self.query_one(Sidebar).narrow(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        sidebar = self.query_one(Sidebar)
        # Run by the sidebar itself: a message sent from here would not bubble past this pane.
        sidebar.call_later(sidebar.action_select)
