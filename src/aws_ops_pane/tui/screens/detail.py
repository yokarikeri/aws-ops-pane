"""Detail of one resource: overview, related resources, JSON (docs/specs/03-tui-ux.md §3.6)."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, ClassVar

from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.screen import Screen
from textual.widgets import OptionList, Static, TabbedContent, TabPane, Tabs
from textual.widgets.option_list import Option
from textual.worker import get_current_worker

from aws_ops_pane.core.adapter import DetailTable, ResourceAdapter
from aws_ops_pane.core.errors import AccessDeniedError, AppError
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.timefmt import to_utc
from aws_ops_pane.core.view import format_cell
from aws_ops_pane.tui.widgets.bars import KeyHints
from aws_ops_pane.tui.widgets.panes import RowList, ScrollPane

_TABS = ("overview", "related", "json")

EnrichFn = Callable[[Resource], dict[str, Any]]


@dataclass(frozen=True, slots=True)
class JumpRequest:
    """Ask the main screen to show the resources behind a relation."""

    origin: ResourceKey
    relation: str
    type_id: str
    focus: ResourceKey | None = None


@dataclass(frozen=True, slots=True)
class ChangeRequest:
    """Ask the main screen to start changing the resource."""

    key: ResourceKey
    action: str
    """Empty: let the user choose one of the actions of the type."""


def _json_default(value: object) -> str:
    if isinstance(value, datetime):
        return to_utc(value).isoformat().replace("+00:00", "Z")
    return str(value)


def resource_json(res: Resource) -> str:
    data: dict[str, object] = dict(res.raw)
    if res.extra:
        data = {"raw": res.raw, "extra": res.extra}
    return json.dumps(data, indent=2, ensure_ascii=False, default=_json_default)


def _rich_table(definition: DetailTable) -> Table:
    table = Table(box=None, padding=(0, 2, 0, 0), header_style="bold")
    for header in definition.headers:
        table.add_column(Text(t(header)), overflow="fold")
    for row in definition.rows:
        table.add_row(*(Text(format_cell(cell)) for cell in row))
    return table


class DetailScreen(Screen[JumpRequest | ChangeRequest | None]):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("1", "tab('overview')", "detail.overview"),
        Binding("2", "tab('related')", "detail.related"),
        Binding("3", "tab('json')", "detail.json"),
        Binding("escape", "close", "action.back", key_display="Esc"),
        Binding("e", "change('update')", "action.edit"),
        Binding("a", "change('')", "action.actions"),
        Binding("d", "change('delete')", "action.delete"),
        # Before the scrolling parts, which would scroll sideways.
        Binding("h,left", "step_tab(-1)", "action.left", show=False, priority=True),
        Binding("l,right", "step_tab(1)", "action.right", show=False, priority=True),
    ]

    def __init__(
        self,
        res: Resource,
        adapter: ResourceAdapter,
        graph: ResourceGraph,
        jumpable_types: frozenset[str],
        enrich: EnrichFn | None = None,
    ) -> None:
        super().__init__()
        self._res = res
        self._adapter = adapter
        self._graph = graph
        self._jumpable_types = jumpable_types
        self._enrich = enrich
        self._jumps: list[JumpRequest] = []

    def compose(self) -> ComposeResult:
        res = self._res
        title = res.label if res.name in (None, res.key.id) else f"{res.name}  ({res.key.id})"
        yield Static(title, id="detail-title", markup=False)
        with TabbedContent(initial="overview", id="detail-tabs"):
            with TabPane(t("detail.overview"), id="overview"), ScrollPane():
                yield Static(self._overview(), id="detail-overview")
                yield Vertical(*self._table_widgets(), id="detail-tables")
                yield Static("", id="detail-status", markup=False)
            with TabPane(t("detail.related"), id="related"):
                yield RowList(*self._related_options(), id="detail-related", markup=False)
            with TabPane(t("detail.json"), id="json"), ScrollPane():
                yield Static(self._json(), id="detail-json")
        yield KeyHints(id="key-hints")

    def on_mount(self) -> None:
        self.query_one(KeyHints).show(self.BINDINGS)
        self.query_one(Tabs).can_focus = False  # the keys always go to the content (TUI-05)
        self._focus_content()
        if self._adapter.lazy and self._enrich is not None and not self._res.extra:
            self.query_one("#detail-status", Static).update(t("detail.loading"))
            self._load_extra(self._enrich)

    # ------------------------------------------------------------------ lazy details (RES-09)

    @work(thread=True)
    def _load_extra(self, enrich: EnrichFn) -> None:
        worker = get_current_worker()
        try:
            extra = enrich(self._res)
        except AppError as exc:
            message = str(exc)
            if isinstance(exc, AccessDeniedError):
                message = t("status.denied", action=exc.action)
            if not worker.is_cancelled:
                self.app.call_from_thread(self._extra_failed, message)
        else:
            if not worker.is_cancelled:
                self.app.call_from_thread(self._extra_loaded, extra)

    def _extra_failed(self, message: str) -> None:
        self.query_one("#detail-status", Static).update(t("detail.failed", message=message))

    def _extra_loaded(self, extra: dict[str, Any]) -> None:
        self._res.extra = extra
        self.query_one("#detail-status", Static).update("")
        self.query_one("#detail-overview", Static).update(self._overview())
        self.query_one("#detail-json", Static).update(self._json())
        tables = self.query_one("#detail-tables", Vertical)
        tables.remove_children()
        tables.mount_all(self._table_widgets())

    # ------------------------------------------------------------------ content

    def _json(self) -> Syntax:
        text = resource_json(self._res)
        return Syntax(text, "json", word_wrap=True, background_color="default")

    def _table_widgets(self) -> list[Static]:
        widgets: list[Static] = []
        for table in self._adapter.detail_tables(self._res, self._graph):
            title = f"{t(table.title)} ({len(table.rows)})"
            widgets.append(Static(title, classes="detail-table-title", markup=False))
            if table.rows:
                widgets.append(Static(_rich_table(table), classes="detail-table"))
        return widgets

    def _overview(self) -> Table:
        table = Table(show_header=False, box=None, padding=(0, 2, 0, 0))
        table.add_column(style="bold", no_wrap=True)
        table.add_column(overflow="fold")
        for field in self._adapter.detail_fields(self._res):
            value = format_cell(field.evaluate(self._res, self._graph), separator="\n")
            table.add_row(Text(t(field.label)), Text(value))
        return table

    def _related_options(self) -> list[Option]:
        options: list[Option] = []
        refs = self._graph.refs(self._res.key)
        if not refs:
            return [Option(t("related.none"), disabled=True)]
        for relation in sorted(refs):
            members = self._graph.by_name(refs[relation])
            options.append(Option(f"{t(f'rel.{relation}')} ({len(members)})", disabled=True))
            for ref in members:
                jumpable = ref.resolved and ref.key.type_id in self._jumpable_types
                label = f"  {self._graph.display_name(ref.key)}"
                if ref.resolved and self._graph.display_name(ref.key) != ref.key.id:
                    label += f"  ({ref.key.id})"
                if not jumpable:
                    label += f"  {t('related.unresolved')}"
                self._jumps.append(
                    JumpRequest(self._res.key, relation, ref.key.type_id, focus=ref.key)
                )
                options.append(Option(label, id=str(len(self._jumps) - 1), disabled=not jumpable))
        return options

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if event.option.id is not None:
            self.dismiss(self._jumps[int(event.option.id)])

    def action_tab(self, tab: str) -> None:
        self.query_one(TabbedContent).active = tab
        self._focus_content()

    def action_step_tab(self, delta: int) -> None:
        index = _TABS.index(self.query_one(TabbedContent).active) + delta
        if 0 <= index < len(_TABS):
            self.action_tab(_TABS[index])

    def on_tabbed_content_tab_activated(self) -> None:
        self._focus_content()  # after a click on a tab

    def _focus_content(self) -> None:
        pane = self.query_one(TabbedContent).active_pane
        if pane is not None:
            pane.query("ScrollPane, RowList").first().focus()

    def action_change(self, action: str) -> None:
        self.dismiss(ChangeRequest(self._res.key, action))

    def action_close(self) -> None:
        self.dismiss(None)
