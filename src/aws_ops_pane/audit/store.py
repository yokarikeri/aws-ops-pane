"""Where the record keeps its files (docs/specs/05-audit.md §3.1)."""

import contextlib
import difflib
import hashlib
import json
import logging
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

from aws_ops_pane.audit.record import ChangeRecord, ChangeStatus, dump_record, parse_record
from aws_ops_pane.core.adapter import Scope
from aws_ops_pane.core.errors import AuditError
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.normalize import restored
from aws_ops_pane.core.registry import AdapterRegistry

log = logging.getLogger(__name__)

LOCK_NAME = ".lock"
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")
_MAX_NAME = 180
_README = """\
# aws-ops-pane change records

Written by aws-ops-pane. One commit before and one after every change.

- `state/<account>/<region or global>/<type>/<id>.json`: the last known state of a resource.
  `git log -p -- <file>` shows its history.
- `changes/<year>/<month>/<change id>/`: one change. `change.yaml` has the context, the
  operations and their results, `request.yaml` the document that was applied, `before/` and
  `after/` the state of the affected resources.

The files are not secret by design, but they describe your infrastructure. Nothing is pushed.
"""


def safe_name(resource_id: str) -> str:
    """A file name for an id. Different ids never share one."""
    name = _UNSAFE.sub("_", resource_id)
    if name == resource_id and len(name) <= _MAX_NAME and not name.startswith("."):
        return name
    digest = hashlib.sha256(resource_id.encode()).hexdigest()[:8]
    return f"{name[:_MAX_NAME].lstrip('.')}-{digest}"


def write_atomically(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


@dataclass(frozen=True, slots=True)
class History:
    records: list[ChangeRecord]
    """Newest first."""
    total: int
    """How many there are, including those beyond the limit."""
    unreadable: int = 0


def _second(path: Path) -> str:
    """The part of the change ID that is a time."""
    return path.parent.name.partition("-")[0]


class AuditStore:
    def __init__(self, directory: Path, registry: AdapterRegistry) -> None:
        self.directory = directory
        self._registry = registry

    @property
    def lock_file(self) -> Path:
        return self.directory / LOCK_NAME

    def prepare(self) -> list[Path]:
        """Create the directory and its README. Returns the files that were written."""
        if not self.directory.exists():
            self.directory.mkdir(parents=True, mode=0o700)
        written = []
        for name, text in (("README.md", _README), (".gitignore", f"/{LOCK_NAME}\n")):
            path = self.directory / name
            if not path.exists():
                write_atomically(path, text)
                written.append(path)
        return written

    def change_dir(self, change_id: str) -> Path:
        return self.directory / "changes" / change_id[:4] / change_id[4:6] / change_id

    def state_path(self, record: ChangeRecord, key: ResourceKey) -> Path:
        adapter = self._registry.get(key.type_id)
        is_global = adapter is not None and adapter.scope is Scope.GLOBAL
        region = "global" if is_global else record.context.region
        base = self.directory / "state" / record.context.account_id / region / key.type_id
        return base / f"{safe_name(key.id)}.json"

    def state_paths(self, record: ChangeRecord) -> list[Path]:
        return [self.state_path(record, key) for key in record.scope_keys]

    def write_record(self, record: ChangeRecord) -> Path:
        path = self.change_dir(record.change_id) / "change.yaml"
        write_atomically(path, dump_record(record))
        return path

    def write_request(self, record: ChangeRecord, request: str) -> None:
        write_atomically(self.change_dir(record.change_id) / "request.yaml", request)

    def read_request(self, record: ChangeRecord) -> str:
        path = self.change_dir(record.change_id) / "request.yaml"
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            raise AuditError(t("audit.read_failed", message=str(exc))) from exc

    def _snapshot_path(self, record: ChangeRecord, stage: str, key: ResourceKey) -> Path:
        name = f"{safe_name(key.id)}.json"
        return self.change_dir(record.change_id) / stage / key.type_id / name

    def _snapshot(self, record: ChangeRecord, stage: str, key: ResourceKey) -> list[str]:
        """Its lines; none if the resource did not exist at that stage."""
        try:
            path = self._snapshot_path(record, stage, key)
            return path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise AuditError(t("audit.read_failed", message=str(exc))) from exc

    def state_before(self, record: ChangeRecord) -> Resource:
        """The target as it was before the change."""
        key = ResourceKey(record.kind, record.target)
        adapter = self._registry.get(key.type_id)
        text = "\n".join(self._snapshot(record, "before", key))
        if adapter is None or not text:
            raise AuditError(t("audit.no_before", id=record.change_id))
        try:
            return restored(adapter, json.loads(text), record.started_at)
        except (ValueError, KeyError, TypeError) as exc:
            raise AuditError(t("audit.read_failed", message=str(exc))) from exc

    def diff(self, record: ChangeRecord) -> str:
        """What the change did to every resource in its scope, as a unified diff (AUD-14)."""
        if record.after != "captured":
            return ""
        lines: list[str] = []
        for key in record.scope_keys:
            before, after = (self._snapshot(record, stage, key) for stage in ("before", "after"))
            names = f"before/{key}", f"after/{key}"
            lines += difflib.unified_diff(before, after, *names, lineterm="")
        return "\n".join(lines)

    def write_snapshots(
        self, record: ChangeRecord, stage: str, snapshots: Mapping[ResourceKey, str]
    ) -> None:
        """Write ``before`` or ``after`` and update ``state``. A missing key was not found."""
        for key in record.scope_keys:
            state = self.state_path(record, key)
            text = snapshots.get(key)
            if text is None:
                state.unlink(missing_ok=True)
                continue
            write_atomically(self._snapshot_path(record, stage, key), text)
            write_atomically(state, text)

    def records(self) -> Iterator[Path]:
        """Every ``change.yaml``, oldest first."""
        yield from sorted(self.directory.glob("changes/*/*/*/change.yaml"))

    def history(self, limit: int) -> History:
        """The latest changes (AUD-14). A damaged record does not hide the others."""
        paths = list(self.records())[::-1]
        end = min(limit, len(paths))
        # The names tell only the second. Read the last one in full, then use the exact time.
        while 0 < end < len(paths) and _second(paths[end]) == _second(paths[end - 1]):
            end += 1
        found, unreadable = [], 0
        for path in paths[:end]:
            try:
                found.append(parse_record(path.read_text(encoding="utf-8"), str(path)))
            except (AuditError, OSError, UnicodeDecodeError) as exc:
                log.warning("cannot read %s: %s", path, exc)
                unreadable += 1
        found.sort(key=lambda record: record.started_at, reverse=True)
        return History(found[:limit], len(paths), unreadable)

    def pending(self) -> list[ChangeRecord]:
        """Changes that were begun but never completed."""
        marker = f"\nstatus: {ChangeStatus.PENDING}\n"
        found = []
        for path in self.records():
            text = ""
            with contextlib.suppress(OSError):
                text = path.read_text(encoding="utf-8")
            if marker in text:
                found.append(parse_record(text, str(path)))
        return found

    def read(self, change_id: str) -> ChangeRecord:
        path = self.change_dir(change_id) / "change.yaml"
        try:
            return parse_record(path.read_text(encoding="utf-8"), str(path))
        except OSError as exc:
            raise AuditError(t("audit.write_failed", message=str(exc))) from exc
