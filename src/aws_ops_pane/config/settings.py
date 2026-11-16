"""The user-written configuration file. Read-only for the app (docs/specs/07-config.md)."""

import tomllib
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from aws_ops_pane.config.paths import default_audit_dir
from aws_ops_pane.core.errors import ConfigError
from aws_ops_pane.core.i18n import available_languages
from aws_ops_pane.core.timefmt import (
    DEFAULT_DATETIME_FORMAT,
    LOCAL,
    check_datetime_format,
    resolve_timezone,
)


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def check_language(value: str) -> str:
    if value not in available_languages():
        raise ValueError(f"unknown language (available: {', '.join(available_languages())})")
    return value


def check_timezone(value: str) -> str:
    resolve_timezone(value)
    return value


class UiSettings(_Section):
    language: str = "en"
    timezone: str = LOCAL
    datetime_format: str = DEFAULT_DATETIME_FORMAT
    theme: str = "textual-dark"
    clipboard: Literal["auto", "command", "osc52"] = "auto"

    _language = field_validator("language")(check_language)
    _timezone = field_validator("timezone")(check_timezone)

    @field_validator("datetime_format")
    @classmethod
    def _datetime_format(cls, value: str) -> str:
        check_datetime_format(value)
        return value


class AwsSettings(_Section):
    default_profile: str = ""
    default_region: str = ""
    regions: tuple[str, ...] = ()
    max_concurrency: int = Field(default=8, ge=1, le=32)


class AuditSettings(_Section):
    enabled: bool = True
    dir: str = ""

    def resolved_dir(self) -> Path:
        return Path(self.dir).expanduser() if self.dir else default_audit_dir()


class EditorSettings(_Section):
    command: str = ""


class ProfileRule(_Section):
    match: str
    protected: bool = False
    read_only: bool = False


class SsoSessionSettings(_Section):
    browser: str = ""


class AccountSettings(_Section):
    name: str = ""


class Settings(_Section):
    ui: UiSettings = UiSettings()
    aws: AwsSettings = AwsSettings()
    audit: AuditSettings = AuditSettings()
    editor: EditorSettings = EditorSettings()
    profile_rules: tuple[ProfileRule, ...] = ()
    sso_sessions: dict[str, SsoSessionSettings] = Field(default_factory=dict)
    accounts: dict[str, AccountSettings] = Field(default_factory=dict)

    def rule_for(self, profile: str) -> ProfileRule | None:
        """The first rule whose pattern matches ``profile``."""
        return next((rule for rule in self.profile_rules if fnmatchcase(profile, rule.match)), None)

    def account_name(self, account_id: str) -> str | None:
        entry = self.accounts.get(account_id)
        return entry.name if entry is not None and entry.name else None

    def browser_for(self, sso_session: str | None) -> str | None:
        entry = self.sso_sessions.get(sso_session or "")
        return entry.browser if entry is not None and entry.browser else None


def load_settings(path: Path) -> Settings:
    """Load and validate the config file. A missing file yields the defaults."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return Settings()
    except OSError as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    try:
        return Settings.model_validate(data)
    except ValidationError as exc:
        lines = [
            f"{path}: {'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors()
        ]
        raise ConfigError("\n".join(lines)) from exc
