"""One-line bars: the context bar at the top and the key hints at the bottom."""

from collections.abc import Iterable

from rich.cells import cell_len
from textual import events
from textual.binding import Binding, BindingType
from textual.content import Content
from textual.widgets import Static

from aws_ops_pane.aws.context import AwsContext
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.timefmt import tz_label
from aws_ops_pane.tui.widths import truncate

SEPARATOR = " │ "
_HINT_SEPARATOR = "  "
_MIN_CALLER = 8
_STYLES = {"read_only": "bold $text-warning", "protected": "bold $text-warning"}
_HINT_RANK = (
    "help",
    "filter",
    "detail",
    "related",
    "change('update')",
    "toggle_sidebar",
    "pick_context",
    "palette",
    "refresh",
    "copy",
    "sort",
    "columns",
    "history",
    "back",
    "quit",
)
"""Main screen actions, most important first. Others are dropped from the right."""


def region_name(code: str) -> str:
    """The name in the display language; the code itself for a region we have no name for."""
    key = f"region.{code}"
    name = t(key)
    return code if name == key else name


def context_text(
    context: AwsContext | None, *, loading: bool = False, width: int | None = None
) -> Content:
    """Where we are and as whom, in the wording of the Management Console (CTX-05).

    The account ID, the region and the marks are always kept (CTX-09). The rest is
    shortened or dropped, least important first, until the text fits in `width` cells.
    """
    parts: dict[str, str] = {}
    if context is None:
        parts["none"] = t("context.none")
    else:
        parts["region"] = region_name(context.region)
        parts["account"] = context.account_text
        parts["caller"] = context.caller_label
        if context.read_only:
            parts["read_only"] = t("context.read_only")
        if context.protected:
            parts["protected"] = t("context.protected")
    parts["zone"] = tz_label()
    if loading:
        parts["loading"] = t("status.loading")

    def excess() -> int:
        return 0 if width is None else cell_len(SEPARATOR.join(parts.values())) - width

    if context is not None and excess() > 0:
        parts["region"] = context.region
    for optional in ("loading", "zone"):
        if excess() > 0:
            parts.pop(optional, None)
    if context is not None and excess() > 0:
        parts["account"] = context.account_id
        if (over := excess()) > 0:
            room = max(cell_len(parts["caller"]) - over, _MIN_CALLER)
            parts["caller"] = truncate(parts["caller"], room, "middle")
    return Content(SEPARATOR).join(
        Content.styled(text, _STYLES.get(name, "")) for name, text in parts.items()
    )


class ContextBar(Static):
    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(context_text(None), id=id, markup=False)
        self._shown_context: AwsContext | None = None
        self._shown_loading = False

    def show(self, context: AwsContext | None, *, loading: bool = False) -> None:
        self._shown_context = context
        self._shown_loading = loading
        self._refit()

    def on_resize(self, _event: events.Resize) -> None:
        self._refit()

    def _refit(self) -> None:
        width = self.content_size.width or None  # 0 before the first layout
        self.update(context_text(self._shown_context, loading=self._shown_loading, width=width))


def described(bindings: Iterable[BindingType]) -> list[Binding]:
    """Bindings that carry a description (an i18n key)."""
    return [b for b in bindings if isinstance(b, Binding) and b.description]


def key_label(binding: Binding) -> str:
    return binding.key_display or binding.key


def hints_text(bindings: Iterable[BindingType], width: int | None = None) -> str:
    """The key hints, without the least important ones if ``width`` cells are not enough."""
    shown = [b for b in described(bindings) if b.show]

    def text() -> str:
        return _HINT_SEPARATOR.join(f"{key_label(b)} {t(b.description)}" for b in shown)

    def rank(index: int) -> tuple[int, int]:
        action = shown[index].action
        return (_HINT_RANK.index(action) if action in _HINT_RANK else len(_HINT_RANK), index)

    while width is not None and len(shown) > 1 and cell_len(text()) > width:
        del shown[max(range(len(shown)), key=rank)]
    return text()


class KeyHints(Static):
    def __init__(self, *, id: str | None = None) -> None:
        super().__init__("", id=id, markup=False)
        self._shown_bindings: list[BindingType] = []

    def show(self, bindings: Iterable[BindingType]) -> None:
        self._shown_bindings = list(bindings)
        self._refit()

    def on_resize(self, _event: events.Resize) -> None:
        self._refit()

    def _refit(self) -> None:
        self.update(hints_text(self._shown_bindings, self.content_size.width or None))
