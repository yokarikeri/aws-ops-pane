"""Which editor to run (docs/specs/04-mutation.md)."""

import shlex
from collections.abc import Mapping

from aws_ops_pane.config.settings import Settings


def editor_command(settings: Settings, environ: Mapping[str, str]) -> list[str]:
    """The config file wins over ``$VISUAL`` and ``$EDITOR``; ``vi`` is the last resort.

    Raises ValueError if the quoting is broken.
    """
    candidates = (settings.editor.command, environ.get("VISUAL"), environ.get("EDITOR"))
    chosen = next((value for value in candidates if value and value.strip()), "vi")
    return shlex.split(chosen)
