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
from aws_ops_pane.core.errors import AppError
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.mutator import Operation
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
        self._gate.current(proposal.template)  # the user may have taken a while to confirm
        active = self._recorder.begin(self._record(proposal), proposal.request)
        try:
            done = self._run(active, proposal, progress)
            if done:
                self._settle(proposal, graph)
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
            target_name=proposal.current.name,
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
        for index, item in enumerate(proposal.operations, start=1):
            progress(index, total, item.operation)
            entry = active.record.operations[index - 1]
            active.update(entry.model_copy(update={"result": OperationResult.RUNNING}))
            finished = self._call(item.operation, entry)
            active.update(finished)
            if finished.result is not OperationResult.SUCCESS:
                return False
        return True

    def _call(self, operation: Operation, entry: OperationRecord) -> OperationRecord:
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
            return entry.model_copy(update=changes)
        request_id = response.get("ResponseMetadata", {}).get("RequestId")
        return entry.model_copy(
            update={"result": OperationResult.SUCCESS, "request_id": request_id}
        )

    def _settle(self, proposal: Proposal, graph: ResourceGraph) -> None:
        """Wait a moment until reads show the change: AWS is eventually consistent."""
        _, mutator = adapter_and_mutator(
            self._registry, proposal.template.kind, proposal.template.action
        )
        key = proposal.current.key
        for attempt in range(_SETTLE_ATTEMPTS):
            if attempt:
                self._sleep(_SETTLE_SECONDS)
            try:
                res = self._gate.fetch([key]).get(key)
            except AppError:
                return  # completing the record reports it
            if res is None or mutator.reached(proposal.desired, mutator.to_spec(res, graph)):
                return
        log.info("%s does not show the change yet", key)
