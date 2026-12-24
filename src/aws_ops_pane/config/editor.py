"""Which editor to run (docs/specs/04-mutation.md)."""

import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path

from aws_ops_pane.config.settings import Settings

_NEED_WAIT = {
    "code": ("--wait", "-w"),
    "code-insiders": ("--wait", "-w"),
    "codium": ("--wait", "-w"),
    "cursor": ("--wait", "-w"),
    "windsurf": ("--wait", "-w"),
    "zed": ("--wait", "-w"),
    "subl": ("--wait", "-w"),
    "gvim": ("-f", "--nofork"),
}
"""Editors that return at once unless told to wait."""


def missing_wait_flag(command: Sequence[str]) -> str | None:
    """The option to add if ``command`` would not wait until the file is closed."""
    flags = _NEED_WAIT.get(Path(command[0]).name)
    return None if flags is None or set(flags) & set(command[1:]) else flags[0]


def _choice(settings: Settings, environ: Mapping[str, str]) -> tuple[str | None, str]:
    """Where the command comes from (None for the last resort), and the command."""
    candidates = (
        ("editor.command", settings.editor.command),
        ("$VISUAL", environ.get("VISUAL")),
        ("$EDITOR", environ.get("EDITOR")),
    )
    return next(
        ((name, value) for name, value in candidates if value and value.strip()), (None, "vi")
    )


def editor_source(settings: Settings, environ: Mapping[str, str]) -> str | None:
    """The setting that decides, such as ``$VISUAL``. None if nothing is set."""
    return _choice(settings, environ)[0]


def editor_command(settings: Settings, environ: Mapping[str, str]) -> list[str]:
    """The config file wins over ``$VISUAL`` and ``$EDITOR``; ``vi`` is the last resort.

    Raises ValueError if the quoting is broken.
    """
    return shlex.split(_choice(settings, environ)[1])
