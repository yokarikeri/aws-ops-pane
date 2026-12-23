"""Writing to the system clipboard (docs/specs/03-tui-ux.md §3.7)."""

import logging
import os
import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from aws_ops_pane.core.errors import AppError

log = logging.getLogger(__name__)

Mode = Literal["auto", "command", "osc52"]
_TIMEOUT_SECONDS = 5


class ClipboardError(AppError):
    """No command could take the text."""


@dataclass(frozen=True, slots=True)
class ClipboardCommand:
    argv: tuple[str, ...]
    encoding: str = "utf-8"

    @property
    def name(self) -> str:
        return self.argv[0]


_WSL = "clip.exe"
_WAYLAND = ClipboardCommand(("wl-copy",))
_X11 = (
    ClipboardCommand(("xclip", "-selection", "clipboard")),
    ClipboardCommand(("xsel", "--clipboard", "--input")),
)
_MACOS = ClipboardCommand(("pbcopy",))


def _wsl_command(path: str) -> ClipboardCommand:
    """The Windows program reads UTF-16LE. A wrapper script of that name takes plain UTF-8."""
    try:
        with Path(path).open("rb") as handle:
            is_windows_program = handle.read(2) == b"MZ"
    except OSError:
        is_windows_program = True
    return ClipboardCommand((_WSL,), "utf-16-le" if is_windows_program else "utf-8")


def find_commands(
    environ: Mapping[str, str] = os.environ, which: Callable[[str], str | None] = shutil.which
) -> list[ClipboardCommand]:
    """Usable commands, best first."""
    candidates: list[ClipboardCommand] = []
    if "WSL_DISTRO_NAME" in environ and (path := which(_WSL)):
        candidates.append(_wsl_command(path))
    if environ.get("WAYLAND_DISPLAY"):
        candidates.append(_WAYLAND)
    if environ.get("DISPLAY"):
        candidates += _X11
    candidates.append(_MACOS)
    return [command for command in candidates if which(command.name)]


def copy(text: str, mode: Mode, commands: list[ClipboardCommand] | None = None) -> str | None:
    """Hand ``text`` to the first command that takes it and return the command's name.

    None means that the terminal has to do it (OSC 52), which only the running app can ask for.
    """
    if mode == "osc52":
        return None
    for command in find_commands() if commands is None else commands:
        try:
            # xclip and wl-copy stay in the background: they must not inherit our pipes.
            subprocess.run(
                command.argv,
                input=text.encode(command.encoding),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_TIMEOUT_SECONDS,
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("clipboard command %s failed: %s", command.name, exc)
        else:
            return command.name
    if mode == "command":
        raise ClipboardError("no clipboard command works")
    return None
