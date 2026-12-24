"""Screens of the change flow (docs/specs/04-mutation.md §3.3, docs/specs/03-tui-ux.md)."""

from collections.abc import Sequence
from typing import ClassVar, Literal

from rich.table import Table
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import Input, Static

from aws_ops_pane.audit.record import ChangeRecord, OperationResult
from aws_ops_pane.aws.context import AwsContext
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.mutator import CREATE, UPDATE
from aws_ops_pane.mutation.document import Problem
from aws_ops_pane.mutation.executor import Outcome
from aws_ops_pane.mutation.gates import Precheck, Proposal
from aws_ops_pane.tui.widgets.bars import KeyHints

_DIFF_STYLES = {"+": "green", "-": "red", "@": "cyan"}
_PRECHECKS = {
    Precheck.DRY_RUN_OK: ("DRY-RUN OK", "green"),
    Precheck.POLICY_OK: ("POLICY OK", "green"),
    Precheck.PARAMS_OK: ("PARAMS OK", "yellow"),
    Precheck.SKIPPED: ("SKIPPED", "yellow"),
    Precheck.POLICY_DENIED: ("POLICY DENIED", "bold yellow"),
    Precheck.FAILED: ("FAILED", "bold red"),
}
RESULT_STYLES = {
    OperationResult.SUCCESS: "green",
    OperationResult.FAILED: "bold red",
    OperationResult.UNKNOWN: "bold yellow",
}


class BusyScreen(ModalScreen[None]):
    """Blocks every key while a worker thread is busy, so nobody quits in the middle."""

    def __init__(self, message: str) -> None:
        super().__init__()
        self._message = message

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static(self._message, id="busy-message", markup=False)

    def show(self, message: str) -> None:
        self.query_one("#busy-message", Static).update(message)


class ProblemsScreen(ModalScreen[bool]):
    """Why the document was rejected. True means: edit it again (MUT-05)."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("e,enter", "answer(True)", "action.edit_again", show=False),
        Binding("escape", "answer(False)", "action.cancel", show=False),
    ]

    def __init__(self, problems: Sequence[Problem]) -> None:
        super().__init__()
        self._problems = list(problems)

    def compose(self) -> ComposeResult:
        text = "\n".join(f"• {problem.text()}" for problem in self._problems)
        with Vertical(classes="dialog"):
            yield Static(t("change.problems"), classes="dialog-title", markup=False)
            with VerticalScroll(classes="dialog-scroll"):
                yield Static(text, id="problems", markup=False)
            yield Static(t("change.problems_hint"), classes="dialog-hint", markup=False)

    def action_answer(self, value: bool) -> None:
        self.dismiss(value)


def diff_text(diff: str) -> Text:
    text = Text()
    for line in diff.splitlines():
        text.append(f"{line}\n", _DIFF_STYLES.get(line[:1], ""))
    return text


def _plan_table(proposal: Proposal) -> Table:
    table = Table(show_header=False, box=None, padding=(0, 2, 0, 0))
    table.add_column(justify="right", no_wrap=True)
    table.add_column(overflow="fold", ratio=1)
    table.add_column(no_wrap=True)
    for index, item in enumerate(proposal.operations, start=1):
        label, style = _PRECHECKS[item.precheck]
        operation = item.operation
        what = Text(f"{operation.service}:{operation.api}", "bold")
        what.append(f"\n{operation.summary}", "red" if operation.destructive else "not bold")
        if item.detail:
            what.append(f"\n{item.detail}", "red not bold")
        table.add_row(f"{index}.", what, Text(label, style))
    return table


class PreviewScreen(Screen[Literal["apply", "edit"] | None]):
    """Diff, calls and what is known about each call (MUT-09)."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("a", "apply", "action.apply"),
        Binding("e", "edit", "action.edit_again"),
        Binding("escape", "cancel", "action.cancel", key_display="Esc"),
    ]

    def __init__(self, proposal: Proposal) -> None:
        super().__init__()
        self._proposal = proposal
        self._editable = proposal.template.action in (CREATE, UPDATE)

    def compose(self) -> ComposeResult:
        proposal = self._proposal
        yield Static(
            t("change.preview", target=_target_text(proposal)), id="detail-title", markup=False
        )
        with VerticalScroll(id="preview"):
            for warning in proposal.warnings:
                yield Static(f"⚠ {warning}", classes="preview-warning", markup=False)
            if proposal.diff:
                yield Static(diff_text(proposal.diff), id="preview-diff")
            count = len(proposal.operations)
            yield Static(t("change.plan", count=count), classes="detail-table-title", markup=False)
            yield Static(_plan_table(proposal), id="preview-plan")
            notes = [t("change.dry_run_note")]
            if any(item.precheck is Precheck.SKIPPED for item in proposal.operations):
                notes.append(t("change.skipped_note"))
            if any(item.precheck is Precheck.POLICY_DENIED for item in proposal.operations):
                notes.append(t("change.policy_note"))
            if proposal.blocked:
                notes = [t("change.blocked")]
            yield Static("\n".join(notes), id="preview-note", markup=False)
        yield KeyHints(id="key-hints")

    def on_mount(self) -> None:
        apply, edit, cancel = self.BINDINGS
        shown = [
            *([] if self._proposal.blocked else [apply]),
            *([edit] if self._editable else []),
            cancel,
        ]
        self.query_one(KeyHints).show(shown)
        self.query_one("#preview").focus()

    def action_apply(self) -> None:
        if self._proposal.blocked:
            self.app.notify(t("change.blocked"), severity="error", markup=False)
        else:
            self.dismiss("apply")

    def action_edit(self) -> None:
        if self._editable:
            self.dismiss("edit")

    def action_cancel(self) -> None:
        self.dismiss(None)


def _target_text(proposal: Proposal) -> str:
    action = t(f"action.on.{proposal.template.action}")
    target, name = proposal.template.target.id, proposal.name
    if name and target and name != target:
        return f"{action} {name} ({target})"
    return f"{action} {target or name}"


class ConfirmApplyScreen(ModalScreen[bool]):
    """Gate 3: where and what, once more (MUT-10)."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "answer(False)", "action.cancel", show=False),
        Binding("y", "yes", "action.yes", show=False),
        Binding("n", "answer(False)", "action.no", show=False),
    ]

    def __init__(self, proposal: Proposal, context: AwsContext) -> None:
        super().__init__()
        self._proposal = proposal
        self._aws_context = context
        self.needs_text = context.protected or proposal.destructive

    def compose(self) -> ComposeResult:
        context = self._aws_context
        account = context.account_id
        if context.account_label:
            account += f" ({context.account_label})"
        profile = context.profile
        if context.protected:
            profile += f"  [{t('context.protected')}]"
        table = Table(show_header=False, box=None, padding=(0, 2, 0, 0))
        table.add_column(style="bold", no_wrap=True)
        table.add_column(overflow="fold")
        for label, value in (
            ("change.profile", profile),
            ("change.account", account),
            ("change.region", context.region),
            ("change.target", _target_text(self._proposal)),
            ("change.operations", str(len(self._proposal.operations))),
        ):
            table.add_row(Text(t(label)), Text(value))
        with Vertical(classes="dialog"):
            yield Static(t("change.confirm"), classes="dialog-title", markup=False)
            yield Static(table, id="confirm-context")
            if self.needs_text:
                expected = self._proposal.confirmation
                yield Static(
                    t("change.type_to_confirm", text=expected), id="confirm-prompt", markup=False
                )
                yield Input(id="confirm-input")
                yield Static(t("change.type_hint"), classes="dialog-hint", markup=False)
            else:
                yield Static(t("change.confirm_hint"), classes="dialog-hint", markup=False)

    def on_mount(self) -> None:
        if self.needs_text:
            self.query_one(Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        if event.value.strip() == self._proposal.confirmation:
            self.dismiss(True)
        else:
            self.app.notify(t("change.type_mismatch"), severity="warning", markup=False)

    def action_yes(self) -> None:
        if not self.needs_text:
            self.dismiss(True)

    def action_answer(self, value: bool) -> None:
        self.dismiss(value)


def results_table(record: ChangeRecord) -> Table:
    """What became of every operation."""
    table = Table(show_header=False, box=None, padding=(0, 2, 0, 0))
    table.add_column(justify="right", no_wrap=True)
    table.add_column(no_wrap=True)
    table.add_column(overflow="fold", ratio=1)
    for item in record.operations:
        what = Text(f"{item.service}:{item.api}")
        if item.error:
            what.append(f"\n{item.error}", "red")
        result = Text(t(f"change.result.{item.result}"), RESULT_STYLES.get(item.result, "dim"))
        table.add_row(f"{item.index}.", result, what)
    return table


class ResultScreen(ModalScreen[None]):
    """What was done, what failed, what was not tried (MUT-11)."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape,enter,q", "close", "action.close", show=False),
    ]

    def __init__(self, outcome: Outcome) -> None:
        super().__init__()
        self._outcome = outcome

    def compose(self) -> ComposeResult:
        outcome = self._outcome
        with Vertical(classes="dialog"):
            title = t(f"change.status.{outcome.status}")
            yield Static(title, id="result-title", classes="dialog-title", markup=False)
            with VerticalScroll(classes="dialog-scroll"):
                yield Static(results_table(outcome.record), id="result-operations")
                for warning in outcome.warnings:
                    yield Static(f"⚠ {warning}", classes="preview-warning", markup=False)
            yield Static(t("help.hint"), classes="dialog-hint", markup=False)

    def action_close(self) -> None:
        self.dismiss(None)
