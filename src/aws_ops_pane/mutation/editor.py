"""The file being edited and the external editor (docs/specs/04-mutation.md §3.6)."""

import os
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from aws_ops_pane.audit.store import safe_name
from aws_ops_pane.core.errors import AppError
from aws_ops_pane.core.i18n import t


@dataclass(frozen=True, slots=True)
class Draft:
    """A document on disk. It is edited in place, so even a crash does not lose it (MUT-14)."""

    path: Path

    @classmethod
    def create(
        cls, directory: Path, kind: str, resource_id: str, text: str, now: datetime
    ) -> Draft:
        stamp = f"{now.astimezone(UTC):%Y%m%dT%H%M%S%f}"
        path = directory / f"{stamp}-{kind}-{safe_name(resource_id)}.yaml"
        try:
            directory.mkdir(parents=True, exist_ok=True)
            directory.chmod(0o700)
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except OSError as exc:
            raise AppError(t("mutation.draft_failed", message=str(exc))) from exc
        draft = cls(path)
        draft.write(text)
        return draft

    def write(self, text: str) -> None:
        try:
            self.path.write_text(text, encoding="utf-8")
        except OSError as exc:
            raise AppError(t("mutation.draft_failed", message=str(exc))) from exc

    def read(self) -> str:
        try:
            return self.path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise AppError(t("mutation.draft_failed", message=str(exc))) from exc

    def discard(self) -> None:
        self.path.unlink(missing_ok=True)


def run_editor(command: Sequence[str], path: Path) -> int:
    """Edit ``path`` in the foreground (MUT-03). The caller suspends the TUI first."""
    try:
        return subprocess.run([*command, str(path)], check=False).returncode
    except OSError as exc:
        raise AppError(t("mutation.editor_failed", message=str(exc))) from exc
