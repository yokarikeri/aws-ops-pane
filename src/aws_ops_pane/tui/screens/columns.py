"""The column chooser (docs/specs/03-tui-ux.md §3.10)."""

from collections.abc import Collection, Sequence
from typing import ClassVar

from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from aws_ops_pane.core.adapter import ColumnDef
from aws_ops_pane.core.i18n import english, t
from aws_ops_pane.tui.widgets.panes import DIALOG_SCROLL, Dialog

_MARKS = {True: "[x]", False: "[ ]"}


def search_text(column: ColumnDef) -> str:
    """What a column is found by: its shown and English names and its key."""
    return f"{t(column.label)}\n{english(column.label)}\n{column.key}"


class _FilterInput(Input):
    """Leaves the space key to the dialog. Printable keys normally win over bindings."""

    def check_consume_key(self, key: str, character: str | None) -> bool:
        return key != "space" and super().check_consume_key(key, character)


class ColumnsScreen(ModalScreen[tuple[str, ...] | None]):
    """Choose the visible columns. Returns their keys in definition order, None if cancelled."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "action.cancel", show=False),
        Binding("down,ctrl+j", "move(1)", "action.down", show=False, priority=True),
        Binding("up,ctrl+k", "move(-1)", "action.up", show=False, priority=True),
        Binding("pagedown", "page('down')", "action.page_down", show=False, priority=True),
        Binding("pageup", "page('up')", "action.page_up", show=False, priority=True),
        Binding("space", "toggle_column", "action.toggle", show=False, priority=True),
    ]

    def __init__(self, columns: Sequence[ColumnDef], visible: Collection[str]) -> None:
        super().__init__()
        self._columns = {column.key: column for column in columns}
        self._visible = set(visible)

    def compose(self) -> ComposeResult:
        with Dialog():
            yield Static(t("dialog.columns"), classes="dialog-title", markup=False)
            yield _FilterInput(placeholder=t("picker.placeholder"), id="columns-input")
            yield OptionList(id="columns-list", classes=DIALOG_SCROLL, markup=False)
            yield Static(t("dialog.columns_hint"), classes="dialog-hint", markup=False)

    def on_mount(self) -> None:
        self._refill("")
        self.query_one(Input).focus()

    def _prompt(self, key: str) -> str:
        return f"{_MARKS[key in self._visible]} {t(self._columns[key].label)}"

    def _refill(self, text: str) -> None:
        term = text.strip().casefold()
        option_list = self.query_one(OptionList)
        option_list.clear_options()
        option_list.add_options(
            Option(self._prompt(key), id=key)
            for key, column in self._columns.items()
            if term in search_text(column).casefold()
        )
        if option_list.option_count:
            option_list.highlighted = 0
        else:
            option_list.add_option(Option(t("picker.empty"), disabled=True))

    def _toggle(self, key: str | None) -> None:
        if key is None:
            return
        self._visible ^= {key}
        self.query_one(OptionList).replace_option_prompt(key, self._prompt(key))

    def on_input_changed(self, event: Input.Changed) -> None:
        event.stop()
        self.query_one(Dialog).hold_size()
        self._refill(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        if not self._visible:
            self.app.notify(t("dialog.columns_none"), severity="warning")
            return
        self.dismiss(tuple(key for key in self._columns if key in self._visible))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """A click toggles, and typing goes on in the input."""
        event.stop()
        self._toggle(event.option.id)
        self.query_one(Input).focus()

    def action_toggle_column(self) -> None:
        option = self.query_one(OptionList).highlighted_option
        self._toggle(option.id if option is not None else None)

    def action_move(self, delta: int) -> None:
        option_list = self.query_one(OptionList)
        if delta > 0:
            option_list.action_cursor_down()
        else:
            option_list.action_cursor_up()

    async def action_page(self, direction: str) -> None:
        await self.query_one(OptionList).run_action(f"page_{direction}")

    def action_cancel(self) -> None:
        self.dismiss(None)
