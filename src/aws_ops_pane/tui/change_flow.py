"""From the ``e`` key to the updated table: the change flow (docs/specs/04-mutation.md §3.3)."""

import asyncio
import logging
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from textual.app import SuspendNotSupported

from aws_ops_pane.audit.record import ChangeRecord, ChangeStatus
from aws_ops_pane.core.errors import AppError
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import ResourceKey
from aws_ops_pane.core.mutator import CREATE, UPDATE, Operation, Spec
from aws_ops_pane.mutation.document import (
    Problem,
    Request,
    Template,
    check_document,
    embed_errors,
    strip_errors,
)
from aws_ops_pane.mutation.editor import Draft
from aws_ops_pane.mutation.executor import Outcome
from aws_ops_pane.mutation.gates import InvalidChangeError, Proposal, StaleError
from aws_ops_pane.mutation.service import ChangeService
from aws_ops_pane.tui.screens.change import (
    BusyScreen,
    ConfirmApplyScreen,
    PreviewScreen,
    ProblemsScreen,
    ResultScreen,
)
from aws_ops_pane.tui.screens.dialogs import ConfirmScreen

if TYPE_CHECKING:
    from aws_ops_pane.tui.app import OpsPaneApp

log = logging.getLogger(__name__)

type Start = Callable[[], tuple[Template, str]]
"""Reads the present state. Returns its template and the text to begin editing with."""


class ChangeFlow:
    """One change. Runs in an asyncio worker of the app; AWS calls go to threads."""

    def __init__(self, app: OpsPaneApp, changes: ChangeService, graph: ResourceGraph) -> None:
        self._app = app
        self._changes = changes
        self._graph = graph

    # ------------------------------------------------------------------ helpers

    async def _busy[T](self, message: str, work: Callable[[], T]) -> T:
        """Run ``work`` in a thread behind a dialog that no key gets past."""
        screen = BusyScreen(message)
        await self._app.push_screen(screen)
        try:
            return await asyncio.to_thread(work)
        finally:
            await screen.dismiss()

    def _notify_error(self, message: str) -> None:
        self._app.notify(message, severity="error", timeout=15, markup=False)

    def _edit(self, draft: Draft) -> int:
        try:
            with self._app.suspend():
                return self._changes.edit(draft)
        except SuspendNotSupported:
            return self._changes.edit(draft)

    # ------------------------------------------------------------------ the flow

    async def run(
        self, action: str, type_id: str, key: ResourceKey | None, request: Request | None = None
    ) -> Outcome | None:
        """Edit if the action needs it, check, confirm, apply. None if nothing was applied.

        ``request`` fills in the document with an earlier change (MUT-16).
        """

        def start() -> tuple[Template, str]:
            if request is not None:
                return self._changes.start_request(request, key, self._graph)
            if action == CREATE:
                near = self._graph.get(key) if key is not None else None
                template = self._changes.start_create(type_id, near, self._graph)
            else:
                assert key is not None
                template = self._changes.start(key, action, self._graph)
            return template, template.text

        edited = action in (CREATE, UPDATE)
        return await (self._edited(start) if edited else self._unedited(start))

    async def _unedited(self, start: Start) -> Outcome | None:
        """There is nothing to write for this action (MUT-15)."""
        template, _ = await self._busy(t("change.reading"), start)
        proposal, problems = await self._prepare(template, template.spec, template.text)
        if proposal is None:
            raise AppError("\n".join(problem.message for problem in problems))
        if await self._confirmed(proposal) != "apply":
            return None
        return await self._apply(proposal)

    async def _edited(self, start: Start) -> Outcome | None:
        while True:
            template, text = await self._busy(t("change.reading"), start)
            draft = self._changes.new_draft(template)
            draft.write(text)
            try:
                outcome = await self._until_applied(template, draft)
            except StaleError as exc:
                self._keep_or_discard((template.text, text), draft)
                if await self._app.push_screen_wait(
                    ConfirmScreen(t("change.stale_retry", message=str(exc)))
                ):
                    continue
                return None
            except BaseException:
                self._keep_or_discard((template.text, text), draft)
                raise
            if outcome is None:
                self._keep_or_discard((template.text, text), draft)
            else:
                draft.discard()
            return outcome

    def _keep_or_discard(self, generated: tuple[str, ...], draft: Draft) -> None:
        """Keep what the user has written, and say where (MUT-14)."""
        try:
            unchanged = strip_errors(draft.read()) in generated
        except AppError:
            unchanged = False
        if unchanged:
            draft.discard()
        else:
            message = t("change.draft_kept", path=draft.path)
            self._app.notify(message, timeout=15, markup=False)

    async def _until_applied(self, template: Template, draft: Draft) -> Outcome | None:
        while True:
            code = self._edit(draft)
            if code != 0:
                self._notify_error(t("change.editor_exit", code=code))
                return None
            text = strip_errors(draft.read())
            if text == template.text:
                self._app.notify(t("change.nothing"), markup=False)
                return None
            desired, problems = check_document(text, template)
            proposal = None
            if desired is not None:
                proposal, problems = await self._prepare(template, desired, text)
            if proposal is None:
                if not await self._app.push_screen_wait(ProblemsScreen(problems)):
                    return None
                draft.write(embed_errors(text, problems))
                continue
            draft.write(text)
            if not proposal.operations:
                self._app.notify(t("change.nothing"), markup=False)
                draft.write(template.text)  # nothing worth keeping
                return None
            choice = await self._confirmed(proposal)
            if choice == "edit":
                continue
            return await self._apply(proposal) if choice == "apply" else None

    async def _prepare(
        self, template: Template, desired: Spec, text: str
    ) -> tuple[Proposal | None, list[Problem]]:
        try:
            proposal = await self._busy(
                t("change.checking"),
                lambda: self._changes.prepare(template, desired, text, self._graph),
            )
        except InvalidChangeError as exc:
            return None, exc.problems
        return proposal, []

    async def _confirmed(self, proposal: Proposal) -> str | None:
        """Preview, then the last question. Saying no there leads back to the preview."""
        while True:
            choice = await self._app.push_screen_wait(PreviewScreen(proposal))
            if choice != "apply":
                return choice
            if await self._app.push_screen_wait(
                ConfirmApplyScreen(proposal, self._changes.context)
            ):
                return "apply"

    async def _apply(self, proposal: Proposal) -> Outcome:
        def progress(index: int, total: int, operation: Operation) -> None:
            api = f"{operation.service}:{operation.api}"
            message = t("change.applying_one", index=index, total=total, api=api)
            self._app.call_from_thread(self._show_progress, message)

        return await self._busy(
            t("change.applying"), lambda: self._changes.apply(proposal, self._graph, progress)
        )

    def _show_progress(self, message: str) -> None:
        if isinstance(self._app.screen, BusyScreen):
            self._app.screen.show(message)

    async def report(self, outcome: Outcome) -> None:
        count = len(outcome.record.operations)
        if outcome.status is ChangeStatus.SUCCESS and not outcome.warnings:
            self._app.notify(t("change.done", count=count), markup=False)
        else:
            await self._app.push_screen_wait(ResultScreen(outcome))

    # ------------------------------------------------------------------ recovery (AUD-08)

    async def recover(self, declined: set[str]) -> None:
        """Offer to complete the records of changes that a crash interrupted."""
        context = self._changes.context
        for record in await asyncio.to_thread(self._changes.interrupted):
            if record.change_id in declined:
                continue
            declined.add(record.change_id)
            where = (record.context.account_id, record.context.region)
            if where != (context.account_id, context.region):
                self._app.notify(_interrupted_elsewhere(record), severity="warning", timeout=15)
                declined.discard(record.change_id)
                continue
            message = t(
                "change.interrupted",
                id=record.change_id,
                target=record.target,
                kind=record.kind,
            )
            if not await self._app.push_screen_wait(ConfirmScreen(message)):
                continue
            resume = partial(self._changes.resume, record.change_id)
            done = await self._busy(t("change.recording"), resume)
            text = "\n".join((t("change.recorded", path=self._changes.audit_dir), *done.warnings))
            self._app.notify(text, timeout=10, markup=False)


def _interrupted_elsewhere(record: ChangeRecord) -> str:
    return t(
        "change.interrupted_elsewhere",
        id=record.change_id,
        account=record.context.account_id,
        region=record.context.region,
    )
