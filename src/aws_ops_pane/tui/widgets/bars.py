"""One-line bars: the context bar at the top and the key hints at the bottom."""

from collections.abc import Iterable
from datetime import datetime

from textual.binding import Binding, BindingType
from textual.widgets import Static

from aws_ops_pane.aws.context import AwsContext
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.timefmt import fmt_dt, tz_label

SEPARATOR = " │ "


def context_text(
    context: AwsContext | None, *, loading: bool = False, fetched_at: datetime | None = None
) -> str:
    """Profile, account and region are always visible (CTX-05)."""
    parts = [t("app.title")]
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
    parts.append(tz_label())
    if loading:
        parts.append(t("status.loading"))
    elif fetched_at is not None:
        parts.append("⟳ " + fmt_dt(fetched_at))
    return SEPARATOR.join(parts)


class ContextBar(Static):
    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(context_text(None), id=id, markup=False)

    def show(
        self,
        context: AwsContext | None,
        *,
        loading: bool = False,
        fetched_at: datetime | None = None,
    ) -> None:
        self.update(context_text(context, loading=loading, fetched_at=fetched_at))


def described(bindings: Iterable[BindingType]) -> list[Binding]:
    """Bindings that carry a description (an i18n key)."""
    return [b for b in bindings if isinstance(b, Binding) and b.description]


def key_label(binding: Binding) -> str:
    return binding.key_display or binding.key


def hints_text(bindings: Iterable[BindingType]) -> str:
    shown = [b for b in described(bindings) if b.show]
    return "  ".join(f"{key_label(b)} {t(b.description)}" for b in shown)


class KeyHints(Static):
    def __init__(self, *, id: str | None = None) -> None:
        super().__init__("", id=id, markup=False)

    def show(self, bindings: Iterable[BindingType]) -> None:
        self.update(hints_text(bindings))
