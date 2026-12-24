"""Apply a confirmed proposal and record it (docs/specs/04-mutation.md §3.7)."""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from botocore import xform_name
from botocore.exceptions import ClientError, ConnectionClosedError, ReadTimeoutError

from aws_ops_pane import __version__
from aws_ops_pane.audit.record import (
    ChangeContext,
    ChangeRecord,
    ChangeStatus,
    OperationRecord,
    OperationResult,
    new_change_id,
)
from aws_ops_pane.audit.recorder import ActiveChange, Recorder
from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.context import AwsContext
from aws_ops_pane.aws.errors import map_exception
from aws_ops_pane.core.errors import AppError, AwsApiError
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.mutator import CREATE, DELETE, UPDATE, Mutator, Operation, Spec
from aws_ops_pane.core.registry import AdapterRegistry
from aws_ops_pane.core.timefmt import now_utc
from aws_ops_pane.mutation.gates import Gate, Proposal, adapter_and_mutator

log = logging.getLogger(__name__)

_SETTLE_ATTEMPTS = 5
_SETTLE_SECONDS = 1.0

type Progress = Callable[[int, int, Operation], None]
"""Called before each operation with its number, the total and the operation."""


@dataclass(frozen=True, slots=True)
class Outcome:
    record: ChangeRecord
    after: dict[ResourceKey, Resource] | None
    """The state after the change; None if it could not be read."""
    warnings: tuple[str, ...]

    @property
    def status(self) -> ChangeStatus:
        return self.record.status


def _plain(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    return value


class Executor:
    def __init__(
        self,
        registry: AdapterRegistry,
        clients: ClientFactory,
        context: AwsContext,
        recorder: Recorder,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._registry = registry
        self._clients = clients
        self._context = context
        self._recorder = recorder
        self._gate = Gate(registry, clients, context)
        self._sleep = sleep

    def apply(self, proposal: Proposal, graph: ResourceGraph, progress: Progress) -> Outcome:
        """Raises ``AppError`` only if nothing has been changed."""
        if proposal.blocked or not proposal.operations:
            raise ValueError("this proposal cannot be applied")
        if proposal.current is not None:
            self._gate.current(proposal.template)  # confirming may have taken a while
        active = self._recorder.begin(self._record(proposal), proposal.request)
        try:
            done = self._run(active, proposal, progress)
            if done:
                (key, *_) = active.record.scope_keys
                self._settle(key, proposal, graph)
        finally:
            completion = active.complete()
        after = None if completion.after is None else dict(completion.after)
        return Outcome(active.record, after, completion.warnings)

    def _record(self, proposal: Proposal) -> ChangeRecord:
        now = now_utc()
        return ChangeRecord(
            change_id=new_change_id(now),
            started_at=now,
            tool_version=__version__,
            context=ChangeContext(
                profile=self._context.profile,
                account_id=self._context.account_id,
                region=self._context.region,
                caller_arn=self._context.caller_arn,
            ),
            kind=proposal.template.kind,
            action=proposal.template.action,
            target=proposal.template.target.id,
            target_name=proposal.name,
            scope=[str(key) for key in proposal.scope],
            operations=[
                OperationRecord(
                    index=index,
                    service=item.operation.service,
                    api=item.operation.api,
                    params=_plain(dict(item.operation.params)),
                    precheck=item.precheck,
                )
                for index, item in enumerate(proposal.operations, start=1)
            ],
        )

    def _run(self, active: ActiveChange, proposal: Proposal, progress: Progress) -> bool:
        """Call the operations in order; stop at the first failure (MUT-11)."""
        total = len(proposal.operations)
        created: str | None = None
        for index, item in enumerate(proposal.operations, start=1):
            operation = item.operation if created is None else item.operation.with_id(created)
            progress(index, total, operation)
            entry = active.record.operations[index - 1].model_copy(
                update={"result": OperationResult.RUNNING, "params": _plain(operation.params)}
            )
            active.update(entry)
            finished, response = self._call_new(operation, entry, new=item.operation.needs_id)
            if operation.creates and finished.result is OperationResult.SUCCESS:
                created = operation.created_id(response)
                if created is None:  # it exists, but the rest of the plan cannot find it
                    error = t("mutation.no_id", api=operation.api)
                    changes = {"result": OperationResult.UNKNOWN, "error": error}
                    finished = finished.model_copy(update=changes)
                else:
                    active.created(ResourceKey(proposal.template.kind, created))
            active.update(finished)
            if finished.result is not OperationResult.SUCCESS:
                return False
        return True

    def _call_new(
        self, operation: Operation, entry: OperationRecord, *, new: bool
    ) -> tuple[OperationRecord, Any]:
        """Other parts of AWS may not know a new resource for a moment."""
        for _ in range(_SETTLE_ATTEMPTS - 1):
            finished, response = self._call(operation, entry)
            if not (new and isinstance(response, AwsApiError) and "NotFound" in response.code):
                return finished, response
            self._sleep(_SETTLE_SECONDS)
        return self._call(operation, entry)

    def _call(self, operation: Operation, entry: OperationRecord) -> tuple[OperationRecord, Any]:
        """The record of the call, and the response or the error."""
        try:
            client = self._clients.client(operation.service)
            response = getattr(client, xform_name(operation.api))(**operation.params)
        except Exception as exc:
            error = map_exception(exc, service=operation.service)
            log.warning("%s:%s failed: %s", operation.service, operation.api, error)
            request_id = None
            if isinstance(exc, ClientError):
                request_id = exc.response.get("ResponseMetadata", {}).get("RequestId")
            # Without an answer nobody knows whether the call had an effect.
            unanswered = isinstance(exc, ReadTimeoutError | ConnectionClosedError)
            result = OperationResult.UNKNOWN if unanswered else OperationResult.FAILED
            changes = {"result": result, "error": str(error), "request_id": request_id}
            return entry.model_copy(update=changes), error
        request_id = response.get("ResponseMetadata", {}).get("RequestId")
        changes = {"result": OperationResult.SUCCESS, "request_id": request_id}
        return entry.model_copy(update=changes), response

    def _settle(self, key: ResourceKey, proposal: Proposal, graph: ResourceGraph) -> None:
        """Wait a moment until reads show the change: AWS is eventually consistent."""
        _, mutator = adapter_and_mutator(
            self._registry, proposal.template.kind, proposal.template.action
        )
        action = proposal.template.action
        for attempt in range(_SETTLE_ATTEMPTS):
            if attempt:
                self._sleep(_SETTLE_SECONDS)
            try:
                res = self._gate.fetch([key]).get(key)
            except AppError:
                return  # completing the record reports it
            if _settled(mutator, action, proposal.desired, res, graph):
                return
        log.info("%s does not show the change yet", key)


def _settled(
    mutator: Mutator[Any], action: str, desired: Spec, res: Resource | None, graph: ResourceGraph
) -> bool:
    if res is None:
        return action != CREATE
    if action == DELETE:
        return False
    if action in (CREATE, UPDATE):
        return mutator.reached(desired, mutator.to_spec(res, graph))
    return mutator.acted(action, res)
