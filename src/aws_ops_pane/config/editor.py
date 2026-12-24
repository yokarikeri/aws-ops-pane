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


def editor_command(settings: Settings, environ: Mapping[str, str]) -> list[str]:
    """The config file wins over ``$VISUAL`` and ``$EDITOR``; ``vi`` is the last resort.

    Raises ValueError if the quoting is broken.
    """
    candidates = (settings.editor.command, environ.get("VISUAL"), environ.get("EDITOR"))
    chosen = next((value for value in candidates if value and value.strip()), "vi")
    return shlex.split(chosen)
