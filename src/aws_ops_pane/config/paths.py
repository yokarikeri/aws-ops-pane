"""File locations following the XDG Base Directory spec (docs/specs/07-config.md §3.1)."""

import os
from pathlib import Path

APP_NAME = "aws-ops-pane"
CONFIG_ENV = "AWS_OPS_PANE_CONFIG"


def _xdg(variable: str, default: str) -> Path:
    value = os.environ.get(variable, "")
    base = Path(value) if value else Path.home() / default
    return base / APP_NAME


def config_file(override: str | None = None) -> Path:
    explicit = override or os.environ.get(CONFIG_ENV, "")
    if explicit:
        return Path(explicit).expanduser()
    return _xdg("XDG_CONFIG_HOME", ".config") / "config.toml"


def state_dir() -> Path:
    return _xdg("XDG_STATE_HOME", ".local/state")


def state_file() -> Path:
    return state_dir() / "state.json"


def log_file() -> Path:
    return state_dir() / "log" / f"{APP_NAME}.log"


def drafts_dir() -> Path:
    return state_dir() / "drafts"


def default_audit_dir() -> Path:
    return _xdg("XDG_DATA_HOME", ".local/share") / "audit"
