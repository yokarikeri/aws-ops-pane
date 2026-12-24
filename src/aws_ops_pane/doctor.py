"""``aws-ops-pane doctor``: check the environment (docs/specs/07-config.md §3.6, CFG-08)."""

import os
import shutil
import subprocess
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from aws_ops_pane.aws.context import list_profiles
from aws_ops_pane.config.editor import editor_command, editor_source, missing_wait_flag
from aws_ops_pane.config.settings import Settings, load_settings
from aws_ops_pane.core.errors import AppError, ConfigError
from aws_ops_pane.core.i18n import t
from aws_ops_pane.tui.clipboard import find_commands

_TIMEOUT_SECONDS = 10

Which = Callable[[str], str | None]


class Level(StrEnum):
    OK = "ok"
    NOTE = "note"
    """Works, but differently from what one might expect."""
    PROBLEM = "problem"


@dataclass(frozen=True, slots=True)
class Finding:
    level: Level
    subject: str
    detail: str


def _tool(name: str, which: Which) -> Finding:
    if which(name) is None:
        return Finding(Level.PROBLEM, name, t("doctor.not_found", name=name))
    try:
        done = subprocess.run(
            [name, "--version"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return Finding(Level.PROBLEM, name, str(exc))
    lines = (done.stdout or done.stderr).splitlines()
    return Finding(Level.OK, name, lines[0] if lines else "")


def _editor(settings: Settings, environ: Mapping[str, str], which: Which) -> Finding:
    subject = t("doctor.editor")
    try:
        command = editor_command(settings, environ)
    except ValueError as exc:
        return Finding(Level.PROBLEM, subject, str(exc))
    path = which(command[0])
    if path is None:
        return Finding(Level.PROBLEM, subject, t("doctor.not_found", name=command[0]))
    flag = missing_wait_flag(command)
    if flag is not None:
        return Finding(Level.PROBLEM, subject, t("doctor.editor_wait", name=command[0], flag=flag))
    source = editor_source(settings, environ)
    detail = " ".join([path, *command[1:]])
    return Finding(Level.OK, subject, f"{detail} ({source})" if source else detail)


def _clipboard(settings: Settings, environ: Mapping[str, str], which: Which) -> Finding:
    subject, mode = t("doctor.clipboard"), settings.ui.clipboard
    commands = [] if mode == "osc52" else find_commands(environ, which)
    if commands:
        return Finding(Level.OK, subject, ", ".join(command.name for command in commands))
    if mode == "command":
        return Finding(Level.PROBLEM, subject, t("doctor.clipboard_none"))
    return Finding(Level.NOTE, subject, t("doctor.clipboard_osc52"))


def _audit_dir(path: Path) -> Finding:
    subject = t("doctor.audit_dir")
    existing = next(parent for parent in (path, *path.parents) if parent.exists())
    if not existing.is_dir() or not os.access(existing, os.W_OK | os.X_OK):
        return Finding(Level.PROBLEM, subject, t("doctor.not_writable", path=existing))
    if existing != path:
        return Finding(Level.OK, subject, t("doctor.audit_new", path=path))
    if not (path / ".git").exists():
        return Finding(Level.NOTE, subject, t("doctor.audit_no_git", path=path))
    return Finding(Level.OK, subject, str(path))


def _profiles() -> Finding:
    subject = t("doctor.profiles")
    try:
        count = len(list_profiles())
    except AppError as exc:
        return Finding(Level.PROBLEM, subject, str(exc))
    return Finding(Level.OK if count else Level.PROBLEM, subject, str(count))


def examine(
    config_path: Path,
    audit_dir: Path | None,
    environ: Mapping[str, str],
    which: Which = shutil.which,
) -> Iterator[Finding]:
    """Run every check. A broken config file is reported and the defaults are used."""
    yield _tool("aws", which)
    yield _tool("git", which)
    subject = t("doctor.config")
    settings = Settings()
    try:
        settings = load_settings(config_path)
    except ConfigError as exc:
        yield Finding(Level.PROBLEM, subject, str(exc))
    else:
        exists = config_path.exists()
        detail = str(config_path) if exists else t("doctor.config_none", path=config_path)
        yield Finding(Level.OK, subject, detail)
    yield _editor(settings, environ, which)
    yield _clipboard(settings, environ, which)
    yield _audit_dir(audit_dir or settings.audit.resolved_dir())
    yield _profiles()


def run(config_path: Path, audit_dir: Path | None, environ: Mapping[str, str]) -> int:
    """Print the findings, one per line. Returns 1 if there is a problem."""
    failed = False
    for finding in examine(config_path, audit_dir, environ):
        failed = failed or finding.level is Level.PROBLEM
        print(f"[{t(f'doctor.level.{finding.level}')}] {finding.subject}: {finding.detail}")
    return int(failed)
