"""One-line bars: the context bar at the top and the key hints at the bottom."""

from collections.abc import Iterable
from datetime import datetime

from rich.cells import cell_len
from textual import events
from textual.binding import Binding, BindingType
from textual.widgets import Static

from aws_ops_pane.aws.context import AwsContext
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.timefmt import fmt_dt, tz_label
from aws_ops_pane.tui.widths import truncate

SEPARATOR = " │ "
_HINT_SEPARATOR = "  "
_MIN_PROFILE = 8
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
    "back",
    "quit",
)
"""Main screen actions, most important first. Others are dropped from the right."""


def context_text(
    context: AwsContext | None,
    *,
    loading: bool = False,
    fetched_at: datetime | None = None,
    width: int | None = None,
) -> str:
    """Profile, account, region and the marks are always kept (CTX-05, CTX-09).

    The rest is dropped, least important first, until the text fits in `width` cells.
    """
    title = t("app.title")
    parts = [title]
    if context is None:
        parts.append(t("context.none"))
    else:
        account = context.account_id
        if context.account_label:
            account = f"{account} ({context.account_label})"
        parts += [context.profile, account, context.region]
        if context.read_only:
            parts.append(t("context.read_only"))
        if context.protected:
            parts.append(t("context.protected"))
    zone = tz_label()
    parts.append(zone)
    status = ""
    if loading:
        status = t("status.loading")
    elif fetched_at is not None:
        status = "⟳ " + fmt_dt(fetched_at)
    if status:
        parts.append(status)
    if width is not None:
        for optional in (title, status, zone):
            if cell_len(SEPARATOR.join(parts)) <= width:
                break
            if optional:
                parts.remove(optional)
        if context is not None and cell_len(SEPARATOR.join(parts)) > width:
            parts[1] = context.account_id  # without the label; the title is gone by now
            excess = cell_len(SEPARATOR.join(parts)) - width
            if excess > 0:
                room = max(cell_len(context.profile) - excess, _MIN_PROFILE)
                parts[0] = truncate(context.profile, room, "middle")
    return SEPARATOR.join(parts)


class ContextBar(Static):
    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(context_text(None), id=id, markup=False)
        self._shown_context: AwsContext | None = None
        self._shown_loading = False
        self._shown_fetched_at: datetime | None = None

    def show(
        self,
        context: AwsContext | None,
        *,
        loading: bool = False,
        fetched_at: datetime | None = None,
    ) -> None:
        self._shown_context = context
        self._shown_loading = loading
        self._shown_fetched_at = fetched_at
        self._refit()

    def on_resize(self, _event: events.Resize) -> None:
        self._refit()

    def _refit(self) -> None:
        self.update(
            context_text(
                self._shown_context,
                loading=self._shown_loading,
                fetched_at=self._shown_fetched_at,
                width=self.content_size.width or None,  # 0 before the first layout
            )
        )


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
