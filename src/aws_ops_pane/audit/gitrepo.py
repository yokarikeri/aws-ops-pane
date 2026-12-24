"""The few Git operations the record needs (docs/specs/05-audit.md §3.4). Never pushes."""

import os
import subprocess
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from aws_ops_pane.core.errors import AuditError
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.timefmt import to_git_date

_TIMEOUT_S = 60
_FALLBACK_IDENTITY = {"user.name": "aws-ops-pane", "user.email": "aws-ops-pane@localhost"}
_REDIRECTING = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_DIR",
    "GIT_INDEX_FILE",
    "GIT_NAMESPACE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_PREFIX",
    "GIT_WORK_TREE",
)
"""Set while Git runs a hook; they would point us at the wrong repository."""


def _run(
    directory: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    base = {key: value for key, value in os.environ.items() if key not in _REDIRECTING}
    try:
        return subprocess.run(
            ["git", "-C", str(directory), *args],
            env={**base, "GIT_TERMINAL_PROMPT": "0", **(env or {})},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AuditError(t("audit.git_failed", command=args[0], message=str(exc))) from exc


def _checked(directory: Path, *args: str, env: dict[str, str] | None = None) -> str:
    done = _run(directory, *args, env=env)
    if done.returncode != 0:
        command = next((arg for arg in args if arg in ("add", "commit", "init")), args[0])
        message = (done.stderr or done.stdout).strip() or f"exit {done.returncode}"
        raise AuditError(t("audit.git_failed", command=command, message=message))
    return done.stdout


class GitRepo:
    """The repository that contains ``directory``."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    @classmethod
    def ensure(cls, directory: Path) -> GitRepo:
        """Use the repository around ``directory``, or create one there (AUD-02)."""
        if _run(directory, "rev-parse", "--is-inside-work-tree").stdout.strip() != "true":
            _checked(directory, "init", "--quiet")
        return cls(directory)

    def _pathspecs(self, paths: Sequence[Path]) -> list[str]:
        """Existing or tracked paths, literally. Git rejects a path that is neither."""
        specs = []
        for path in dict.fromkeys(paths):
            spec = f":(literal){path.relative_to(self.directory)}"
            if path.exists() or _checked(self.directory, "ls-files", "--", spec):
                specs.append(spec)
        return specs

    def commit(self, paths: Sequence[Path], message: str, when: datetime) -> None:
        """Commit exactly ``paths``, whatever else is staged (AUD-07)."""
        specs = self._pathspecs(paths)
        identity = [
            part
            for key, value in _FALLBACK_IDENTITY.items()
            if _run(self.directory, "config", key).returncode != 0
            for part in ("-c", f"{key}={value}")
        ]
        date = to_git_date(when)
        _checked(self.directory, "add", "--all", "--", *specs)
        _checked(
            self.directory,
            "-c",
            "core.hooksPath=/dev/null",
            *identity,
            "commit",
            "--quiet",
            "--cleanup=whitespace",
            f"--message={message}",
            "--",
            *specs,
            env={"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date},
        )

    def unstage(self, paths: Sequence[Path]) -> None:
        """Best effort, after a failed commit."""
        specs = [f":(literal){path.relative_to(self.directory)}" for path in paths]
        if _run(self.directory, "rev-parse", "--verify", "HEAD").returncode == 0:
            _run(self.directory, "reset", "--quiet", "--", *specs)
        else:
            _run(self.directory, "rm", "--cached", "--quiet", "--ignore-unmatch", "--", *specs)

    def is_clean(self, paths: Sequence[Path]) -> bool:
        """Whether ``paths`` are committed as they are on disk."""
        specs = [f":(literal){path.relative_to(self.directory)}" for path in paths]
        return not _checked(self.directory, "status", "--porcelain", "--", *specs)
