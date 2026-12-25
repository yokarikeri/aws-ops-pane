"""Building blocks shared by the screens: one set of movement keys, and dialogs (TUI-17, TUI-18)."""

from typing import ClassVar

from textual.binding import Binding, BindingType
from textual.containers import Vertical, VerticalScroll
from textual.geometry import Size
from textual.layout import ArrangeResult, Layout
from textual.layouts.vertical import VerticalLayout
from textual.widget import Widget
from textual.widgets import DataTable, OptionList

DIALOG_SCROLL = "dialog-scroll"
"""CSS class of the part of a dialog that scrolls. At most one per dialog."""


class RowTable[CellType](DataTable[CellType]):
    """A table of rows. Home and End go to the first and last row, not column."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("j", "cursor_down", "action.down", key_display="↓ j", show=False),
        Binding("k", "cursor_up", "action.up", key_display="↑ k", show=False),
        Binding("g,home", "scroll_top", "action.top", key_display="g Home", show=False),
        Binding("G,end", "scroll_bottom", "action.bottom", key_display="G End", show=False),
        Binding("pageup", "page_up", "action.page_up", key_display="PgUp", show=False),
        Binding("pagedown", "page_down", "action.page_down", key_display="PgDn", show=False),
    ]


class RowList(OptionList):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("j", "cursor_down", "action.down", show=False),
        Binding("k", "cursor_up", "action.up", show=False),
        Binding("g", "first", "action.top", show=False),
        Binding("G", "last", "action.bottom", show=False),
    ]


class ScrollPane(VerticalScroll):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("j", "scroll_down", "action.down", show=False),
        Binding("k", "scroll_up", "action.up", show=False),
        Binding("g", "scroll_home", "action.top", show=False),
        Binding("G", "scroll_end", "action.bottom", show=False),
    ]


class DialogLayout(VerticalLayout):
    """Vertical, but what does not fit is taken from the scrolling part only.

    A CSS ``max-height`` on that part cannot do this: it knows neither the height of the
    other parts nor how high the dialog may become.
    """

    name = "dialog"

    def arrange(
        self, parent: Widget, children: list[Widget], size: Size, greedy: bool = True
    ) -> ArrangeResult:
        placements = super().arrange(parent, children, size, greedy)
        if not size.height:  # measuring the natural height
            return placements
        bottom = max((p.region.bottom + p.margin.bottom for p in placements), default=0)
        excess = bottom - size.height
        if excess <= 0:
            return placements
        arranged: ArrangeResult = []
        shift = 0
        for placement in placements:
            region = placement.region.translate((0, -shift))
            if placement.widget.has_class(DIALOG_SCROLL):
                shift = min(excess, max(region.height - 1, 0))
                region = region.shrink((0, 0, shift, 0))
            arranged.append(placement._replace(region=region))
        return arranged


class Dialog(Vertical):
    """The box of a modal screen: as high as its content, within the limit of the CSS."""

    def __init__(self, *children: Widget, classes: str = "") -> None:
        super().__init__(*children, classes=f"dialog {classes}".strip())
        self._dialog_layout = DialogLayout()

    @property
    def layout(self) -> Layout:
        """Not set as a style: styles accept Textual's own layouts only."""
        return self._dialog_layout

    def hold_size(self) -> None:
        """Keep the scrolling part as high as it is now, however few entries remain."""
        for part in self.query(f".{DIALOG_SCROLL}"):
            part.styles.min_height = max(part.outer_size.height, 1)
