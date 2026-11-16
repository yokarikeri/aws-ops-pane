"""State the app remembers between runs. Written by the app (docs/specs/07-config.md §3.3)."""

import contextlib
import logging
import os
import tempfile
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1


class _Part(BaseModel):
    model_config = ConfigDict(extra="ignore")


class LastContext(_Part):
    profile: str = ""
    region: str = ""


class UiState(_Part):
    language: str | None = None
    timezone: str | None = None
    sidebar_collapsed: bool = False


class ViewPrefs(_Part):
    columns: list[str] | None = None
    sort: tuple[str, str] | None = None


class AppState(_Part):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    schema_version: int = Field(default=SCHEMA_VERSION, alias="schema")
    last_context: LastContext = LastContext()
    ui: UiState = UiState()
    views: dict[str, ViewPrefs] = Field(default_factory=dict)


def load_state(path: Path) -> AppState:
    """Load the state file. Anything unreadable falls back to defaults (CFG-05)."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return AppState()
    except OSError as exc:
        log.warning("cannot read state file %s: %s", path, exc)
        return AppState()
    try:
        state = AppState.model_validate_json(text)
    except ValidationError as exc:
        log.warning("ignoring broken state file %s: %s", path, exc)
        return AppState()
    if state.schema_version != SCHEMA_VERSION:
        log.warning("ignoring state file %s with unknown schema %s", path, state.schema_version)
        return AppState()
    return state


def save_state(path: Path, state: AppState) -> None:
    """Write atomically: a temp file in the same directory, then replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = state.model_dump_json(by_alias=True, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        Path(tmp_name).replace(path)
    except BaseException:
        with contextlib.suppress(OSError):
            Path(tmp_name).unlink()
        raise
