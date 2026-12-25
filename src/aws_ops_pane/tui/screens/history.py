"""Past changes: the list, one of them, and using it again (TUI-16, AUD-14)."""

from typing import ClassVar

from rich.table import Table
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.screen import Screen
from textual.widgets import DataTable, Input, Static
from textual.worker import get_current_worker

from aws_ops_pane.audit.record import ChangeRecord, ChangeStatus
from aws_ops_pane.audit.store import History
from aws_ops_pane.core.errors import AppError
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.timefmt import fmt_dt
from aws_ops_pane.mutation.service import ChangeService
from aws_ops_pane.tui.screens.change import diff_text, results_table
from aws_ops_pane.tui.widgets.bars import KeyHints
from aws_ops_pane.tui.widgets.panes import RowTable, ScrollPane

_STATUS_STYLES = {
    ChangeStatus.SUCCESS: "green",
    ChangeStatus.FAILED: "bold red",
    ChangeStatus.PARTIAL: "bold yellow",
}
_COLUMNS = ("time", "status", "action", "target", "kind", "where")


def _target(record: ChangeRecord) -> str:
    names = dict.fromkeys(filter(None, (record.target_name, record.target)))
    return " ".join(name.rpartition("/")[2] or name for name in names) or "-"


def _status(record: ChangeRecord) -> Text:
    return Text(t(f"history.status.{record.status}"), _STATUS_STYLES.get(record.status, "yellow"))


def _action(record: ChangeRecord) -> str:
    return t(f"action.on.{record.action}")


def _where(record: ChangeRecord) -> str:
    return f"{record.context.account_id} {record.context.region}"


def _search_text(record: ChangeRecord) -> str:
    parts = (
        fmt_dt(record.started_at),
        str(_status(record)),
        _action(record),
        record.action,
        record.kind,
        record.target,
        record.target_name or "",
        _where(record),
        record.context.profile,
        record.change_id,
        *(operation.api for operation in record.operations),
    )
    return "\n".join(parts).casefold()


class HistoryScreen(Screen[ChangeRecord | None]):
    """Newest first. Returns the record to use again."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("enter", "open", "action.detail", key_display="Enter"),
        Binding("u", "reuse", "action.reuse"),
        Binding("slash", "filter", "action.filter", key_display="/"),
        Binding("escape", "back", "action.back", key_display="Esc"),
    ]

    def __init__(self, changes: ChangeService) -> None:
        super().__init__()
        self._changes = changes
        self._history = History([], 0)
        self._shown: dict[str, ChangeRecord] = {}

    def compose(self) -> ComposeResult:
        yield Static(t("history.title"), id="detail-title", markup=False)
        yield Input(id="filter-input", placeholder=t("picker.placeholder"))
        yield RowTable[str | Text](id="history-table", cursor_type="row", zebra_stripes=False)
        yield Static(t("status.loading"), id="table-message", classes="visible", markup=False)
        yield KeyHints(id="key-hints")

    def on_mount(self) -> None:
        self.query_one(KeyHints).show(self.BINDINGS)
        self._table.add_columns(*(t(f"history.col.{name}") for name in _COLUMNS))
        self._table.focus()
        self._load()

    @property
    def _table(self) -> DataTable[str | Text]:
        return self.query_one("#history-table", DataTable)

    @work(thread=True)
    def _load(self) -> None:
        history = self._changes.history()
        if not get_current_worker().is_cancelled:
            self.app.call_from_thread(self._loaded, history)

    def _loaded(self, history: History) -> None:
        self._history = history
        self._refill("")
        if history.unreadable:
            message = t("history.unreadable", count=history.unreadable)
            self.app.notify(message, severity="warning", markup=False)

    def _refill(self, text: str) -> None:
        terms = text.casefold().split()
        self._shown = {
            record.change_id: record
            for record in self._history.records
            if all(term in _search_text(record) for term in terms)
        }
        table = self._table
        table.clear()
        for change_id, record in self._shown.items():
            table.add_row(
                Text(fmt_dt(record.started_at)),
                _status(record),
                Text(_action(record)),
                Text(_target(record)),
                Text(record.kind),
                Text(_where(record)),
                key=change_id,
            )
        title = t("history.count", shown=len(self._shown), total=self._history.total)
        self.query_one("#detail-title", Static).update(title)
        message = self.query_one("#table-message", Static)
        message.set_class(not self._shown, "visible")
        empty = "history.no_match" if self._history.records else "history.empty"
        message.update(t(empty, path=self._changes.audit_dir))

    def _selected(self) -> ChangeRecord | None:
        table = self._table
        if not table.is_valid_row_index(table.cursor_row):
            return None
        key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        return self._shown.get(str(key))

    # ------------------------------------------------------------------ keys

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        self.action_open()

    def action_open(self) -> None:
        record = self._selected()
        if record is None:
            return

        def closed(reuse: bool | None) -> None:
            if reuse:
                self.dismiss(record)

        self.app.push_screen(RecordScreen(self._changes, record), closed)

    def action_reuse(self) -> None:
        record = self._selected()
        if record is not None:
            self.dismiss(record)

    def action_filter(self) -> None:
        box = self.query_one(Input)
        box.add_class("active")
        box.focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        self._refill(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._table.focus()

    def action_back(self) -> None:
        box = self.query_one(Input)
        if box.has_class("active"):
            box.value = ""
            box.remove_class("active")
            self._table.focus()
        else:
            self.dismiss(None)


class RecordScreen(Screen[bool]):
    """One change: context, operations, what it did, what was asked for. True: use it again."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("u", "answer(True)", "action.reuse"),
        Binding("escape", "answer(False)", "action.back", key_display="Esc"),
    ]

    def __init__(self, changes: ChangeService, record: ChangeRecord) -> None:
        super().__init__()
        self._changes = changes
        self._record = record

    def compose(self) -> ComposeResult:
        record = self._record
        title = f"{_action(record)} {_target(record)}"
        yield Static(title, id="detail-title", markup=False)
        with ScrollPane(id="preview"):
            yield Static(self._overview(), id="record-overview")
            yield _heading("history.operations")
            yield Static(results_table(record), id="record-operations")
            yield _heading("history.diff")
            yield Static(self._diff(), id="record-diff")
            yield _heading("history.request")
            yield Static(self._request(), id="record-request")
        yield KeyHints(id="key-hints")

    def on_mount(self) -> None:
        self.query_one(KeyHints).show(self.BINDINGS)
        self.query_one("#preview").focus()

    def _overview(self) -> Table:
        record, context = self._record, self._record.context
        table = Table(show_header=False, box=None, padding=(0, 2, 0, 0))
        table.add_column(style="bold", no_wrap=True)
        table.add_column(overflow="fold")
        finished = fmt_dt(record.finished_at) if record.finished_at else "-"
        for label, value in (
            ("history.col.status", _status(record)),
            ("history.col.time", Text(f"{fmt_dt(record.started_at)} - {finished}")),
            ("change.target", Text(f"{record.kind} {record.target or '-'}")),
            ("change.profile", Text(context.profile)),
            ("change.account", Text(context.account_id)),
            ("change.region", Text(context.region)),
            ("history.caller", Text(context.caller_arn)),
            ("history.id", Text(record.change_id)),
        ):
            table.add_row(Text(t(label)), value)
        return table

    def _diff(self) -> Text:
        if self._record.after != "captured":
            return Text(t("history.no_after"), "dim")
        try:
            diff = self._changes.recorded_diff(self._record)
        except AppError as exc:
            return Text(str(exc), "red")
        return diff_text(diff) if diff else Text(t("history.no_diff"), "dim")

    def _request(self) -> Text:
        try:
            return Text(self._changes.recorded_text(self._record))
        except AppError as exc:
            return Text(str(exc), "red")

    def action_answer(self, value: bool) -> None:
        self.dismiss(value)


def _heading(key: str) -> Static:
    return Static(t(key), classes="detail-table-title", markup=False)
