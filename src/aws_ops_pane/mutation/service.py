"""Everything the UI needs to change things in one context."""

import logging
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from pydantic import ValidationError

from aws_ops_pane.audit.record import ChangeRecord
from aws_ops_pane.audit.recorder import Completion, Recorder
from aws_ops_pane.audit.store import History
from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.context import AwsContext
from aws_ops_pane.config.editor import editor_command
from aws_ops_pane.config.settings import Settings
from aws_ops_pane.core.errors import AppError
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.mutator import CREATE, UPDATE, Spec
from aws_ops_pane.core.registry import AdapterRegistry
from aws_ops_pane.core.timefmt import now_utc
from aws_ops_pane.mutation.document import (
    Request,
    Template,
    read_request,
    render_request,
    spec_data,
)
from aws_ops_pane.mutation.editor import Draft, run_editor
from aws_ops_pane.mutation.executor import Executor, Outcome, Progress
from aws_ops_pane.mutation.gates import Gate, Proposal, adapter_and_mutator

log = logging.getLogger(__name__)

HISTORY_LIMIT = 300


class ChangeService:
    def __init__(
        self,
        registry: AdapterRegistry,
        clients: ClientFactory,
        context: AwsContext,
        settings: Settings,
        *,
        audit_dir: Path,
        drafts_dir: Path,
        environ: Mapping[str, str],
    ) -> None:
        self.context = context
        self.audit_dir = audit_dir
        self._registry = registry
        self._settings = settings
        self._drafts_dir = drafts_dir
        self._environ = environ
        self._gate = Gate(registry, clients, context)
        self._recorder = Recorder(
            audit_dir, registry, self._gate.fetch, enabled=settings.audit.enabled
        )
        self._executor = Executor(registry, clients, context, self._recorder)

    # ------------------------------------------------------------------ files, UI thread

    def new_draft(self, template: Template) -> Draft:
        return Draft.create(
            self._drafts_dir,
            template.kind,
            template.target.id or template.action,
            template.text,
            now_utc(),
        )

    def edit(self, draft: Draft) -> int:
        """Run the editor in the foreground and return its exit code."""
        try:
            command = editor_command(self._settings, self._environ)
        except ValueError as exc:
            raise AppError(t("mutation.editor_failed", message=str(exc))) from exc
        return run_editor(command, draft.path)

    # ------------------------------------------------------------------ AWS, worker threads

    def _writable(self) -> None:
        """The last line of defence; the UI does not get here (MUT-13)."""
        if self.context.read_only:
            raise AppError(t("mutation.read_only_context"))

    def start(self, key: ResourceKey, action: str, graph: ResourceGraph) -> Template:
        self._writable()
        return self._gate.start(key, action, graph)

    def start_create(self, type_id: str, near: Resource | None, graph: ResourceGraph) -> Template:
        self._writable()
        return self._gate.start_create(type_id, near, graph)

    def start_request(
        self, request: Request, key: ResourceKey | None, graph: ResourceGraph
    ) -> tuple[Template, str]:
        """The template of the present state, and the document that asks for ``request``.

        ``key`` may be another resource of the same type (MUT-16).
        """
        if request.action == CREATE:
            template = self.start_create(request.kind, None, graph)
        else:
            assert key is not None and key.type_id == request.kind
            template = self.start(key, request.action, graph)
        editable = request.action in (CREATE, UPDATE)
        return template, render_request(template, request) if editable else template.text

    def prepare(
        self, template: Template, desired: Spec, request: str, graph: ResourceGraph
    ) -> Proposal:
        self._writable()
        return self._gate.prepare(template, desired, request, graph)

    def apply(self, proposal: Proposal, graph: ResourceGraph, progress: Progress) -> Outcome:
        self._writable()
        return self._executor.apply(proposal, graph, progress)

    # ------------------------------------------------------------------ history (AUD-14)

    def history(self) -> History:
        return self._recorder.store.history(HISTORY_LIMIT)

    def recorded_text(self, record: ChangeRecord) -> str:
        """The document that was applied."""
        return self._recorder.store.read_request(record)

    def recorded_diff(self, record: ChangeRecord) -> str:
        return self._recorder.store.diff(record)

    def recorded_request(self, record: ChangeRecord, graph: ResourceGraph) -> Request:
        """What to ask for to repeat a change: for an update, only what it changed (MUT-16)."""
        request = read_request(self.recorded_text(record))
        if request.action != UPDATE:
            return request
        _, mutator = adapter_and_mutator(self._registry, request.kind, UPDATE)
        before = self._recorder.store.state_before(record)
        try:
            old = mutator.to_spec(before, graph)
            new = mutator.spec_model.model_validate(request.spec)
        except ValidationError as exc:
            raise AppError(t("audit.read_failed", message=str(exc))) from exc
        try:
            new = mutator.resolve(before, new, graph)
        except ValueError:  # it names something that is gone; the gate will say so
            log.info("cannot resolve the document of %s", record.change_id)
        return replace(request, spec=spec_data(new), before=spec_data(old))

    # ------------------------------------------------------------------ recovery (AUD-08)

    def interrupted(self) -> list[ChangeRecord]:
        return self._recorder.interrupted()

    def resume(self, change_id: str) -> Completion:
        return self._recorder.resume(
            change_id, account_id=self.context.account_id, region=self.context.region
        )
