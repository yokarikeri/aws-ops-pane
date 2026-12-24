"""Record a change in two commits, one before and one after it (docs/specs/05-audit.md §3.3)."""

import fcntl
import logging
import shutil
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from aws_ops_pane.audit.gitrepo import GitRepo
from aws_ops_pane.audit.record import ChangeRecord, ChangeStatus, OperationRecord, OperationResult
from aws_ops_pane.audit.store import AuditStore
from aws_ops_pane.core.errors import AppError, AuditError
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.normalize import normalized_json
from aws_ops_pane.core.registry import AdapterRegistry
from aws_ops_pane.core.timefmt import fmt_dt, now_utc, tz_label

log = logging.getLogger(__name__)

type Current = Mapping[ResourceKey, Resource]
type FetchCurrent = Callable[[Iterable[ResourceKey]], Current]
"""Fetch the present state; deleted resources are missing from the result."""


@dataclass(frozen=True, slots=True)
class Completion:
    status: ChangeStatus
    after: Current | None
    """None if the state after the change could not be read."""
    warnings: tuple[str, ...] = ()
    """The change itself is done; something about its record went wrong."""


def commit_message(record: ChangeRecord, stage: str) -> str:
    target = f" {record.target}" if record.target else ""
    name = f" ({' '.join(record.target_name.split())})" if record.target_name else ""
    done = f" [{record.status}]" if record.status is not ChangeStatus.PENDING else ""
    when = record.finished_at or record.started_at
    apis = ", ".join(dict.fromkeys(f"{op.service}:{op.api}" for op in record.operations))
    return "\n".join(
        (
            f"{stage}({record.kind}): {record.action}{target}{name}{done}",
            "",
            f"Change-Id: {record.change_id}",
            f"Profile: {record.context.profile}",
            f"Account: {record.context.account_id}",
            f"Region: {record.context.region}",
            f"Caller: {record.context.caller_arn}",
            f"Time: {fmt_dt(when)} {tz_label()}",
            f"Operations: {len(record.operations)} ({apis})",
        )
    )


class _Lock:
    """One writer per audit directory, also across processes (AUD-09)."""

    def __init__(self, path: Path) -> None:
        self._file: TextIO = path.open("a", encoding="utf-8")
        try:
            fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self._file.close()
            raise AuditError(t("audit.locked", path=path.parent)) from exc

    def release(self) -> None:
        self._file.close()


class ActiveChange:
    """A change whose state before it has been committed. Call ``complete`` exactly once."""

    def __init__(self, recorder: Recorder, record: ChangeRecord, lock: _Lock | None) -> None:
        self.record = record
        self._recorder = recorder
        self._lock = lock

    def update(self, operation: OperationRecord) -> None:
        """Save the progress of one operation, so that a crash does not lose it."""
        self.record.operations[operation.index - 1] = operation
        if self._lock is None:
            return
        try:
            self._recorder.store.write_record(self.record)
        except OSError:
            log.exception("cannot save the progress of %s", self.record.change_id)

    def created(self, key: ResourceKey) -> None:
        """The change has created this resource: it now belongs to the record."""
        self.record.target = key.id
        self.record.scope.append(str(key))

    def complete(self, status: ChangeStatus | None = None) -> Completion:
        """Record the results and the state after the change. Does not raise."""
        self.record.status = status or self.record.outcome()
        self.record.finished_at = now_utc()
        try:
            return self._recorder.finish(self.record, recorded=self._lock is not None)
        finally:
            if self._lock is not None:
                self._lock.release()
                self._lock = None


class Recorder:
    def __init__(
        self,
        directory: Path,
        registry: AdapterRegistry,
        fetch: FetchCurrent,
        *,
        enabled: bool = True,
    ) -> None:
        self.store = AuditStore(directory, registry)
        self.enabled = enabled
        self._registry = registry
        self._fetch = fetch

    # ------------------------------------------------------------------ a change

    def begin(self, record: ChangeRecord, request: str) -> ActiveChange:
        """Commit the state before the change. If this raises, do not change anything."""
        if not self.enabled:
            return ActiveChange(self, record, None)
        store = self.store
        try:
            created = store.prepare()
            lock = _Lock(store.lock_file)
        except OSError as exc:
            raise AuditError(t("audit.write_failed", message=str(exc))) from exc
        try:
            self._record_before(record, request, created)
        except OSError as exc:
            lock.release()
            raise AuditError(t("audit.write_failed", message=str(exc))) from exc
        except BaseException:
            lock.release()
            raise
        return ActiveChange(self, record, lock)

    def _record_before(self, record: ChangeRecord, request: str, created: list[Path]) -> None:
        store = self.store
        repo = GitRepo.ensure(store.directory)
        before = self._snapshots(self._fetch(record.scope_keys))
        states = store.state_paths(record)
        backup = {path: path.read_bytes() if path.exists() else None for path in states}
        paths = [store.change_dir(record.change_id), *states, *created]
        try:
            store.write_snapshots(record, "before", before)
            store.write_request(record, request)
            store.write_record(record)
            repo.commit(paths, commit_message(record, "pre"), record.started_at)
        except BaseException:
            # Leave no trace of a change that will not happen.
            repo.unstage(paths)
            shutil.rmtree(store.change_dir(record.change_id), ignore_errors=True)
            for path, content in {**backup, **dict.fromkeys(created)}.items():
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(content)
            raise

    def finish(self, record: ChangeRecord, *, recorded: bool) -> Completion:
        warnings: list[str] = []
        after: Current | None = None
        try:
            after = self._fetch(record.scope_keys)
        except AppError as exc:
            log.warning("cannot read the state after %s: %s", record.change_id, exc)
            warnings.append(t("audit.after_unavailable", message=str(exc)))
        if recorded:
            record.after = "unavailable" if after is None else "captured"
            try:
                if after is not None:
                    self.store.write_snapshots(record, "after", self._snapshots(after))
                self.store.write_record(record)
                self._commit(record)
            except (AuditError, OSError) as exc:
                log.exception("cannot record the result of %s", record.change_id)
                warnings.append(t("audit.commit_postponed", message=str(exc)))
        return Completion(record.status, after, tuple(warnings))

    def _commit(self, record: ChangeRecord) -> None:
        paths = [self.store.change_dir(record.change_id), *self.store.state_paths(record)]
        when = record.finished_at or record.started_at
        GitRepo.ensure(self.store.directory).commit(paths, commit_message(record, "apply"), when)

    def _snapshots(self, current: Current) -> dict[ResourceKey, str]:
        found = {}
        for key, res in current.items():
            adapter = self._registry.get(key.type_id)
            if adapter is None:
                raise ValueError(f"unknown resource type: {key.type_id}")
            found[key] = normalized_json(adapter, res)
        return found

    # ------------------------------------------------------------------ recovery

    def interrupted(self) -> list[ChangeRecord]:
        """Changes that a crash left unfinished (AUD-08).

        Also commits finished records whose commit had failed. Returns nothing while another
        instance holds the lock: the pending change may be its own.
        """
        if not self.enabled or not self.store.directory.exists():
            return []
        try:
            lock = _Lock(self.store.lock_file)
        except AuditError, OSError:
            return []
        try:
            pending = self.store.pending()
            self._commit_leftovers({record.change_id for record in pending})
            return pending
        finally:
            lock.release()

    def _commit_leftovers(self, pending: set[str]) -> None:
        repo = GitRepo(self.store.directory)
        root = self.store.directory / "changes"
        if not root.exists() or repo.is_clean([root]):
            return
        for path in self.store.records():
            change_id = path.parent.name
            if change_id not in pending and not repo.is_clean([path.parent]):
                self._commit(self.store.read(change_id))

    def resume(self, change_id: str, *, account_id: str, region: str) -> Completion:
        """Complete the record of an interrupted change with the present state."""
        record = self.store.read(change_id)
        context = record.context
        if (context.account_id, context.region) != (account_id, region):
            raise AuditError(
                t("audit.wrong_context", account=context.account_id, region=context.region)
            )
        for operation in record.operations:
            if operation.result is OperationResult.RUNNING:
                operation.result = OperationResult.UNKNOWN
        lock = _Lock(self.store.lock_file)
        return ActiveChange(self, record, lock).complete(ChangeStatus.INTERRUPTED)
