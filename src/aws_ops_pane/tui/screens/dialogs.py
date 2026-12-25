"""Small modal screens: filterable picker, confirmation, help."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import ClassVar

from rich.table import Table
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from aws_ops_pane.core.i18n import t
from aws_ops_pane.tui.widgets.panes import DIALOG_SCROLL, Dialog, ScrollPane


@dataclass(frozen=True, slots=True)
class PickerItem:
    id: str
    label: str
    search: str = ""
    """Extra text the filter matches besides the label."""
    disabled: bool = False


class PickerScreen(ModalScreen[str | None]):
    """Type to narrow the list, move with the arrow keys, Enter to choose, Esc to cancel."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "action.cancel", show=False),
        Binding("down,ctrl+j", "move(1)", "action.down", show=False, priority=True),
        Binding("up,ctrl+k", "move(-1)", "action.up", show=False, priority=True),
        Binding("pagedown", "page('down')", "action.page_down", show=False, priority=True),
        Binding("pageup", "page('up')", "action.page_up", show=False, priority=True),
    ]

    def __init__(self, title: str, items: Sequence[PickerItem], *, empty: str = "") -> None:
        super().__init__()
        self._title = title
        self._items = list(items)
        self._empty = empty or t("picker.empty")

    def compose(self) -> ComposeResult:
        with Dialog():
            yield Static(self._title, classes="dialog-title", markup=False)
            yield Input(placeholder=t("picker.placeholder"), id="picker-input")
            yield OptionList(id="picker-list", classes=DIALOG_SCROLL, markup=False)

    def on_mount(self) -> None:
        self._refill("")
        self.query_one(Input).focus()

    def _refill(self, text: str) -> None:
        terms = text.casefold().split()
        options = [
            Option(item.label, id=item.id, disabled=item.disabled)
            for item in self._items
            if all(term in f"{item.label}\n{item.search}".casefold() for term in terms)
        ]
        option_list = self.query_one(OptionList)
        option_list.clear_options()
        if not options:
            option_list.add_option(Option(self._empty, disabled=True))
            return
        option_list.add_options(options)
        first = next((i for i, option in enumerate(options) if not option.disabled), None)
        option_list.highlighted = first

    def on_input_changed(self, event: Input.Changed) -> None:
        self.query_one(Dialog).hold_size()
        self._refill(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        option_list = self.query_one(OptionList)
        option = option_list.highlighted_option
        if option is not None and not option.disabled and option.id is not None:
            self.dismiss(option.id)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if event.option.id is not None:
            self.dismiss(event.option.id)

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


class ConfirmScreen(ModalScreen[bool]):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("y,enter", "answer(True)", "action.yes", show=False),
        Binding("n,escape", "answer(False)", "action.no", show=False),
    ]

    def __init__(self, message: str) -> None:
        super().__init__()
        self._message = message

    def compose(self) -> ComposeResult:
        with Dialog():
            yield Static(self._message, id="confirm-message", markup=False)
            yield Static(t("dialog.confirm_hint"), classes="dialog-hint", markup=False)

    def action_answer(self, value: bool) -> None:
        self.dismiss(value)


class HelpScreen(ModalScreen[None]):
    """Key list generated from the real bindings (TUI-14)."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape,q,question_mark,enter", "close", "action.close", show=False),
    ]

    def __init__(self, entries: Sequence[tuple[str, str]]) -> None:
        super().__init__()
        self._entries = list(entries)

    def compose(self) -> ComposeResult:
        table = Table(show_header=False, box=None, padding=(0, 2, 0, 0))
        table.add_column(style="bold", no_wrap=True)
        table.add_column()
        for key, description in self._entries:
            table.add_row(Text(key), Text(description))
        with Dialog():
            yield Static(t("help.title"), classes="dialog-title", markup=False)
            with ScrollPane(classes=DIALOG_SCROLL):
                yield Static(table, id="help-table")
            yield Static(t("help.hint"), classes="dialog-hint", markup=False)

    def action_close(self) -> None:
        self.dismiss(None)
