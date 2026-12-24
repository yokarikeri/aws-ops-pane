"""Everything the UI needs to change things in one context."""

from collections.abc import Mapping
from pathlib import Path

from aws_ops_pane.audit.record import ChangeRecord
from aws_ops_pane.audit.recorder import Completion, Recorder
from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.context import AwsContext
from aws_ops_pane.config.editor import editor_command
from aws_ops_pane.config.settings import Settings
from aws_ops_pane.core.errors import AppError
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.mutator import Spec
from aws_ops_pane.core.registry import AdapterRegistry
from aws_ops_pane.core.timefmt import now_utc
from aws_ops_pane.mutation.document import Template
from aws_ops_pane.mutation.editor import Draft, run_editor
from aws_ops_pane.mutation.executor import Executor, Outcome, Progress
from aws_ops_pane.mutation.gates import Gate, Proposal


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

    def prepare(
        self, template: Template, desired: Spec, request: str, graph: ResourceGraph
    ) -> Proposal:
        self._writable()
        return self._gate.prepare(template, desired, request, graph)

    def apply(self, proposal: Proposal, graph: ResourceGraph, progress: Progress) -> Outcome:
        self._writable()
        return self._executor.apply(proposal, graph, progress)

    # ------------------------------------------------------------------ recovery (AUD-08)

    def interrupted(self) -> list[ChangeRecord]:
        return self._recorder.interrupted()

    def resume(self, change_id: str) -> Completion:
        return self._recorder.resume(
            change_id, account_id=self.context.account_id, region=self.context.region
        )
