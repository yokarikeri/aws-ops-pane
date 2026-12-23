"""The organization definition file (docs/specs/10-organization.md §3.2)."""

import json
from collections import Counter
from collections.abc import Iterable
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from aws_ops_pane.core.errors import ConfigError

API_VERSION = "aws-ops-pane/v1"
KIND = "org.definition"
ROOT = "Root"
ACCOUNT_TARGET = "account:"
MANAGEMENT = "management"
"""Reserved account name in assignments: the management account."""

AccountId = Annotated[str, Field(pattern=r"^\d{12}$")]
Name = Annotated[str, Field(min_length=1, max_length=128)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class OrganizationalUnit(_Model):
    path: Annotated[str, Field(pattern=r"^[^/]+(/[^/]+)*$")]
    governed: bool = False
    """Register the OU with AWS Control Tower."""

    @property
    def parent(self) -> str:
        return self.path.rpartition("/")[0] or ROOT

    @property
    def name(self) -> str:
        return self.path.rpartition("/")[2]


class Account(_Model):
    name: Annotated[str, Field(min_length=1, max_length=50)]
    email: Annotated[str, Field(pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$", max_length=64)]
    ou: str = ROOT
    tags: dict[str, str] = Field(default_factory=dict)


class LogRetention(_Model):
    logs_days: Annotated[int, Field(ge=1)] = 365
    access_logs_days: Annotated[int, Field(ge=1)] = 365


class LandingZone(_Model):
    version: Annotated[str, Field(pattern=r"^4\.\d+$")] = "4.0"
    governed_regions: Annotated[tuple[str, ...], Field(min_length=1)]
    log_archive_account: str
    audit_account: str
    retention: LogRetention = LogRetention()
    manage_identity_center: bool = False
    auto_enroll: bool = True


class ServiceControlPolicy(_Model):
    name: Name
    description: str = ""
    targets: tuple[str, ...] = ()
    statements: Annotated[tuple[dict[str, Any], ...], Field(min_length=1)]

    def document(self) -> dict[str, Any]:
        return {"Version": "2012-10-17", "Statement": [dict(item) for item in self.statements]}

    def content(self) -> str:
        return json.dumps(self.document(), separators=(",", ":"), ensure_ascii=False)


class PermissionSet(_Model):
    name: Annotated[str, Field(pattern=r"^[\w+=,.@-]{1,32}$")]
    description: str = ""
    session_duration: Annotated[str, Field(pattern=r"^PT(\d+H)?(\d+M)?$")] = "PT1H"
    managed_policies: tuple[str, ...] = ()


class Group(_Model):
    name: Name
    description: str = ""
    members: tuple[str, ...] = ()


class Assignment(_Model):
    group: str
    permission_set: str
    accounts: Annotated[tuple[str, ...], Field(min_length=1)]


class IdentityCenter(_Model):
    permission_sets: tuple[PermissionSet, ...] = ()
    groups: tuple[Group, ...] = ()
    assignments: tuple[Assignment, ...] = ()


def _duplicates(values: Iterable[str]) -> list[str]:
    return sorted(value for value, count in Counter(values).items() if count > 1)


class OrgDefinition(_Model):
    api_version: Annotated[str, Field(alias="apiVersion", pattern=f"^{API_VERSION}$")]
    kind: Annotated[str, Field(pattern=rf"^{KIND}$")]
    management_account_id: AccountId
    home_region: str
    organizational_units: tuple[OrganizationalUnit, ...] = ()
    accounts: tuple[Account, ...] = ()
    landing_zone: LandingZone | None = None
    service_control_policies: tuple[ServiceControlPolicy, ...] = ()
    identity_center: IdentityCenter | None = None

    @model_validator(mode="after")
    def _check_references(self) -> OrgDefinition:
        errors = [*self._duplicate_errors(), *self._reference_errors()]
        if self.landing_zone is not None:
            errors += self._landing_zone_errors(self.landing_zone)
        elif any(ou.governed for ou in self.organizational_units):
            errors.append("organizational_units: governed needs a landing_zone")
        if errors:
            raise ValueError("; ".join(errors))
        return self

    def _duplicate_errors(self) -> list[str]:
        idc = self.identity_center or IdentityCenter()
        checks = {
            "organizational_units.path": [ou.path for ou in self.organizational_units],
            "accounts.name": [account.name for account in self.accounts],
            "accounts.email": [account.email.lower() for account in self.accounts],
            "service_control_policies.name": [p.name for p in self.service_control_policies],
            "identity_center.permission_sets.name": [p.name for p in idc.permission_sets],
            "identity_center.groups.name": [g.name for g in idc.groups],
        }
        return [
            f"{where}: duplicate {value!r}"
            for where, values in checks.items()
            for value in _duplicates(values)
        ]

    def _reference_errors(self) -> list[str]:
        errors: list[str] = []
        ous = {ROOT, *(ou.path for ou in self.organizational_units)}
        accounts = {account.name for account in self.accounts}
        if MANAGEMENT in accounts:
            errors.append(f"accounts: the name {MANAGEMENT!r} is reserved")
        for ou in self.organizational_units:
            if ou.parent not in ous:
                errors.append(f"organizational_units: parent of {ou.path!r} is not defined")
        for account in self.accounts:
            if account.ou not in ous:
                errors.append(f"accounts: {account.name!r} refers to unknown OU {account.ou!r}")
        for policy in self.service_control_policies:
            for target in policy.targets:
                name = target.removeprefix(ACCOUNT_TARGET)
                known = name in accounts if target.startswith(ACCOUNT_TARGET) else target in ous
                if not known:
                    errors.append(
                        f"service_control_policies: {policy.name!r} has unknown target {target!r}"
                    )
        idc = self.identity_center or IdentityCenter()
        groups = {group.name for group in idc.groups}
        permission_sets = {item.name for item in idc.permission_sets}
        for item in idc.assignments:
            if item.group not in groups:
                errors.append(f"assignments: unknown group {item.group!r}")
            if item.permission_set not in permission_sets:
                errors.append(f"assignments: unknown permission set {item.permission_set!r}")
            errors += [
                f"assignments: unknown account {name!r}"
                for name in item.accounts
                if name not in accounts | {MANAGEMENT}
            ]
        return errors

    def _landing_zone_errors(self, zone: LandingZone) -> list[str]:
        errors: list[str] = []
        by_name = {account.name: account for account in self.accounts}
        if self.home_region not in zone.governed_regions:
            errors.append("landing_zone: governed_regions must include home_region")
        if zone.log_archive_account == zone.audit_account:
            errors.append("landing_zone: log_archive_account and audit_account must differ")
        ous: set[str] = set()
        for name in (zone.log_archive_account, zone.audit_account):
            if name in by_name:
                ous.add(by_name[name].ou)
            else:
                errors.append(f"landing_zone: unknown account {name!r}")
        if len(ous) > 1 or any(ou == ROOT or "/" in ou for ou in ous):
            errors.append(
                "landing_zone: both service accounts must be in the same OU directly under Root"
            )
        errors += [
            f"organizational_units: {ou.path!r} is protected by the landing zone; remove governed"
            for ou in self.organizational_units
            if ou.governed and ou.path in ous
        ]
        governed = {ou.path for ou in self.organizational_units if ou.governed}
        errors += [
            f"organizational_units: {ou.path!r} is governed but its parent is not"
            for ou in self.organizational_units
            if ou.governed and ou.parent not in governed | {ROOT}
        ]
        return errors


def parse_definition(text: str, source: str = "org.yaml") -> OrgDefinition:
    """Validate the YAML text. Raises ``ConfigError`` naming the file, key and reason."""
    try:
        data = YAML(typ="safe", pure=True).load(text)
    except YAMLError as exc:
        raise ConfigError(f"{source}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{source}: must be a YAML mapping")
    try:
        return OrgDefinition.model_validate(data)
    except ValidationError as exc:
        lines = [
            f"{source}: {'.'.join(str(part) for part in error['loc']) or '(file)'}: {error['msg']}"
            for error in exc.errors()
        ]
        raise ConfigError("\n".join(lines)) from exc


def load_definition(path: Path) -> tuple[OrgDefinition, str]:
    """The validated definition and its source text (kept for the run record)."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    return parse_definition(text, str(path)), text


def render_template(management_account_id: str, email: str) -> str:
    """The starter definition. Account addresses are plus-addressed variants of ``email``."""
    local, _, domain = email.partition("@")
    if not local or not domain:
        raise ConfigError(f"not an email address: {email!r}")
    text = files("aws_ops_pane.org").joinpath("template.yaml").read_text(encoding="utf-8")
    text = (
        text.replace("@@MANAGEMENT_ACCOUNT_ID@@", management_account_id)
        .replace("@@EMAIL_LOCAL@@", local)
        .replace("@@EMAIL_DOMAIN@@", domain)
    )
    parse_definition(text, "template")
    return text
