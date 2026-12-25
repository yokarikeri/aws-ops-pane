"""Profiles, login commands and the active AWS context (docs/specs/01-context-auth.md)."""

import contextlib
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import botocore.session

from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.errors import map_exception
from aws_ops_pane.config.settings import Settings
from aws_ops_pane.core.errors import AppError, AuthExpiredError, CredentialsError

log = logging.getLogger(__name__)

FALLBACK_REGION = "us-east-1"
_ROLE_ARN = re.compile(r"^arn:[^:]+:iam::(\d{12}):role/(?:.*/)?([^/]+)$")
_ASSUMED_ROLE_ARN = re.compile(r"^arn:[^:]+:sts::\d*:assumed-role/([^/]+)/(.+)$")
_USER_ARN = re.compile(
    r"^arn:[^:]+:(?:iam|sts)::\d*:(?:(?:user|federated-user)/(?:.*/)?([^/]+)|(root))$"
)
_SSO_ROLE = re.compile(r"^AWSReservedSSO_(.+)_[0-9a-f]+$")
_GENERATED_SESSION = "botocore-session-"
_MAX_SOURCE_DEPTH = 8


class ProfileKind(StrEnum):
    SSO = "sso"
    LOGIN = "login"
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class ProfileInfo:
    name: str
    kind: ProfileKind
    sso_session: str | None = None
    account_id: str | None = None
    role_name: str | None = None
    region: str | None = None


@dataclass(frozen=True, slots=True)
class LoginCommand:
    argv: tuple[str, ...]
    env: dict[str, str]
    """Extra environment variables for the command (for example BROWSER)."""


@dataclass(frozen=True, slots=True)
class AwsContext:
    profile: str
    region: str
    account_id: str
    caller_arn: str
    account_name: str | None = None
    """From the config file, else the name or the alias that AWS knows (CTX-11)."""
    protected: bool = False
    read_only: bool = False

    def same_caller(self, other: AwsContext) -> bool:
        """Whether global resources look the same from both contexts."""
        return (self.profile, self.account_id, self.caller_arn) == (
            other.profile,
            other.account_id,
            other.caller_arn,
        )

    @property
    def account_text(self) -> str:
        """``name (ID)`` as in the Management Console, or just the ID."""
        return account_text(self.account_id, self.account_name)

    @property
    def caller_label(self) -> str:
        """Who we are, as in the Management Console: ``role/session`` or the user name."""
        if match := _ASSUMED_ROLE_ARN.match(self.caller_arn):
            role, session = match.groups()
            if sso := _SSO_ROLE.match(role):
                role = sso.group(1)
            return role if session.startswith(_GENERATED_SESSION) else f"{role}/{session}"
        if match := _USER_ARN.match(self.caller_arn):
            return str(match.group(1) or match.group(2))
        return self.profile


def account_text(account_id: str, name: str | None) -> str:
    return f"{name} ({account_id})" if name else account_id


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _kind_and_session(
    name: str, profiles: Mapping[str, Mapping[str, Any]]
) -> tuple[ProfileKind, str | None]:
    """Follow ``source_profile`` to find how credentials are ultimately obtained."""
    current = name
    for _ in range(_MAX_SOURCE_DEPTH):
        config = profiles.get(current, {})
        if _text(config.get("sso_session")) or _text(config.get("sso_start_url")):
            return ProfileKind.SSO, _text(config.get("sso_session"))
        if _text(config.get("login_session")):
            return ProfileKind.LOGIN, None
        source = _text(config.get("source_profile"))
        if source is None or source == current:
            break
        current = source
    return ProfileKind.OTHER, None


def _profile_info(name: str, profiles: Mapping[str, Mapping[str, Any]]) -> ProfileInfo:
    config = profiles.get(name, {})
    kind, sso_session = _kind_and_session(name, profiles)
    account_id = _text(config.get("sso_account_id"))
    role_name = _text(config.get("sso_role_name"))
    match = _ROLE_ARN.match(_text(config.get("role_arn")) or "")
    if match is not None:
        account_id, role_name = match.group(1), match.group(2)
    return ProfileInfo(
        name=name,
        kind=kind,
        sso_session=sso_session,
        account_id=account_id,
        role_name=role_name,
        region=_text(config.get("region")),
    )


def list_profiles() -> list[ProfileInfo]:
    """Profiles from the shared config and credentials files, sorted by name."""
    profiles = botocore.session.Session().full_config.get("profiles", {})
    return [_profile_info(name, profiles) for name in sorted(profiles)]


def find_profile(name: str) -> ProfileInfo:
    profiles = botocore.session.Session().full_config.get("profiles", {})
    if name not in profiles:
        raise CredentialsError(f"profile not found: {name}")
    return _profile_info(name, profiles)


def login_command(profile: ProfileInfo, settings: Settings) -> LoginCommand | None:
    """The command that renews credentials for ``profile``, if there is one."""
    if profile.kind is ProfileKind.SSO:
        env: dict[str, str] = {}
        browser = settings.browser_for(profile.sso_session)
        if browser:
            env["BROWSER"] = browser
        return LoginCommand(("aws", "sso", "login", "--profile", profile.name), env)
    if profile.kind is ProfileKind.LOGIN:
        return LoginCommand(("aws", "login", "--profile", profile.name), {})
    return None


def connect(
    profile: ProfileInfo,
    region: str,
    settings: Settings,
    *,
    read_only: bool = False,
) -> tuple[ClientFactory, AwsContext]:
    """Create clients and confirm who we are (CTX-04). Raises ``AwsError`` on failure."""
    clients = ClientFactory(profile.name, region, max_concurrency=settings.aws.max_concurrency)
    try:
        identity = clients.client("sts").get_caller_identity()
    except Exception as exc:
        raise map_exception(exc, service="sts") from exc
    account_id = str(identity["Account"])
    rule = settings.rule_for(profile.name)
    context = AwsContext(
        profile=profile.name,
        region=region,
        account_id=account_id,
        caller_arn=str(identity["Arn"]),
        account_name=settings.account_name(account_id) or _registered_name(clients),
        protected=bool(rule and rule.protected),
        read_only=read_only or bool(rule and rule.read_only),
    )
    return clients, context


def _registered_name(clients: ClientFactory) -> str | None:
    """The account name, else the alias. Best effort: neither may be permitted."""
    with contextlib.suppress(Exception):
        name = _text(clients.client("account").get_account_information().get("AccountName"))
        if name:
            return name
    with contextlib.suppress(Exception):
        aliases = clients.client("iam").list_account_aliases().get("AccountAliases", [])
        if aliases:
            return str(aliases[0])
    return None


def list_regions(profile: ProfileInfo, favorites: Sequence[str]) -> list[str]:
    """Favorites first, then the regions enabled for the account.

    Falls back to the SDK's static list when the account cannot be asked (CTX-02),
    for example because the session has expired.
    """
    try:
        clients = ClientFactory(profile.name, profile.region or FALLBACK_REGION)
    except AppError:
        return list(dict.fromkeys(favorites))
    names: list[str]
    try:
        response = clients.client("ec2").describe_regions()
        names = sorted(str(item["RegionName"]) for item in response.get("Regions", []))
    except Exception as exc:
        mapped = map_exception(exc, service="ec2")
        level = logging.INFO if isinstance(mapped, AuthExpiredError) else logging.WARNING
        log.log(level, "falling back to the static region list: %s", mapped)
        names = sorted(clients.static_regions())
    ordered = [*favorites, *names]
    if profile.region:
        ordered.insert(0, profile.region)
    return list(dict.fromkeys(ordered))
