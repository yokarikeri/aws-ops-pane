"""Resolve start-up values by precedence (docs/specs/07-config.md §3.5)."""

from collections.abc import Mapping
from dataclasses import dataclass

from aws_ops_pane.config.settings import Settings, check_language, check_timezone
from aws_ops_pane.config.state import AppState
from aws_ops_pane.core.errors import ConfigError


@dataclass(frozen=True, slots=True)
class CliArgs:
    profile: str | None = None
    region: str | None = None
    read_only: bool = False
    config: str | None = None
    audit_dir: str | None = None
    lang: str | None = None
    tz: str | None = None


@dataclass(frozen=True, slots=True)
class Startup:
    profile: str | None
    """None means: ask with the picker."""
    region: str | None
    """None means: use the profile's own region, or ask."""
    language: str
    timezone: str
    read_only: bool


def _first(*candidates: str | None) -> str | None:
    return next((value for value in candidates if value), None)


def resolve_startup(
    args: CliArgs, env: Mapping[str, str], state: AppState, settings: Settings
) -> Startup:
    """Precedence: command line, environment, state file, config file."""
    profile = _first(
        args.profile,
        env.get("AWS_PROFILE"),
        state.last_context.profile,
        settings.aws.default_profile,
    )
    # The remembered region belongs to the remembered profile only.
    remembered = state.last_context.region if profile == state.last_context.profile else None
    region = _first(
        args.region,
        env.get("AWS_REGION"),
        env.get("AWS_DEFAULT_REGION"),
        remembered,
        settings.aws.default_region,
    )
    language = _first(args.lang, state.ui.language, settings.ui.language) or "en"
    timezone = _first(args.tz, state.ui.timezone, settings.ui.timezone) or "local"
    try:
        check_language(language)
        check_timezone(timezone)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    return Startup(
        profile=profile,
        region=region,
        language=language,
        timezone=timezone,
        read_only=args.read_only,
    )
