"""Detail of one resource: overview, related resources, JSON (docs/specs/03-tui-ux.md §3.6)."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar

from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import VerticalScroll
from textual.screen import Screen
from textual.widgets import OptionList, Static, TabbedContent, TabPane
from textual.widgets.option_list import Option

from aws_ops_pane.core.adapter import ColumnDef, DetailTable
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.timefmt import to_utc
from aws_ops_pane.core.view import format_cell
from aws_ops_pane.tui.widgets.bars import KeyHints


@dataclass(frozen=True, slots=True)
class JumpRequest:
    """Ask the main screen to show the resources behind a relation."""

    origin: ResourceKey
    relation: str
    type_id: str
    focus: ResourceKey | None = None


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


class DetailScreen(Screen[JumpRequest | None]):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "close", "action.back", key_display="Esc"),
        Binding("1", "tab('overview')", "detail.overview"),
        Binding("2", "tab('related')", "detail.related"),
        Binding("3", "tab('json')", "detail.json"),
    ]

    def __init__(
        self,
        res: Resource,
        fields: Sequence[ColumnDef],
        graph: ResourceGraph,
        jumpable_types: frozenset[str],
        tables: Sequence[DetailTable] = (),
    ) -> None:
        super().__init__()
        self._res = res
        self._fields = list(fields)
        self._graph = graph
        self._jumpable_types = jumpable_types
        self._tables = list(tables)
        self._jumps: list[JumpRequest] = []

    def compose(self) -> ComposeResult:
        res = self._res
        title = res.label if res.name is None else f"{res.name}  ({res.key.id})"
        yield Static(title, id="detail-title", markup=False)
        with TabbedContent(initial="overview", id="detail-tabs"):
            with TabPane(t("detail.overview"), id="overview"), VerticalScroll():
                yield Static(self._overview(), id="detail-overview")
                for table in self._tables:
                    title = f"{t(table.title)} ({len(table.rows)})"
                    yield Static(title, classes="detail-table-title", markup=False)
                    if table.rows:
                        yield Static(_rich_table(table), classes="detail-table")
            with TabPane(t("detail.related"), id="related"):
                yield OptionList(*self._related_options(), id="detail-related", markup=False)
            with TabPane(t("detail.json"), id="json"), VerticalScroll():
                yield Static(
                    Syntax(resource_json(res), "json", word_wrap=True, background_color="default"),
                    id="detail-json",
                )
        yield KeyHints(id="key-hints")

    def on_mount(self) -> None:
        self.query_one(KeyHints).show(self.BINDINGS)

    def _overview(self) -> Table:
        table = Table(show_header=False, box=None, padding=(0, 2, 0, 0))
        table.add_column(style="bold", no_wrap=True)
        table.add_column(overflow="fold")
        for field in self._fields:
            value = format_cell(field.evaluate(self._res, self._graph), separator="\n")
            table.add_row(Text(t(field.label)), Text(value))
        return table

    def _related_options(self) -> list[Option]:
        options: list[Option] = []
        refs = self._graph.refs(self._res.key)
        if not refs:
            return [Option(t("related.none"), disabled=True)]
        for relation in sorted(refs):
            members = refs[relation]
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
        if tab == "related":
            self.query_one("#detail-related", OptionList).focus()

    def action_close(self) -> None:
        self.dismiss(None)
