"""Turn the difference between the definition and the current state into steps (ORG-03).

Pure functions: no AWS calls. Steps carry names, not IDs, because later steps depend on
things that earlier steps create.
"""

from collections.abc import Collection
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from aws_ops_pane.core.i18n import t
from aws_ops_pane.org.definition import (
    ACCOUNT_TARGET,
    MANAGEMENT,
    ROOT,
    IdentityCenter,
    LandingZone,
    OrgDefinition,
)
from aws_ops_pane.org.inventory import CONFIG_PRINCIPAL, SERVICE_ROLES, OrgState

AUTO_ENROLL = "INHERITANCE_DRIFT"


class Stage(StrEnum):
    """In execution order."""

    ORGANIZATION = "organization"
    OU = "ou"
    ACCOUNT = "account"
    LANDING_ZONE = "landing-zone"
    BASELINE = "baseline"
    POLICY = "policy"
    IDENTITY_CENTER = "identity-center"


class Action(StrEnum):
    ENABLE_SCP = "enable-scp"
    DISABLE_CONFIG_ACCESS = "disable-config-access"
    CREATE_OU = "create-ou"
    CREATE_ACCOUNT = "create-account"
    MOVE_ACCOUNT = "move-account"
    TAG_ACCOUNT = "tag-account"
    CREATE_SERVICE_ROLE = "create-service-role"
    CREATE_LANDING_ZONE = "create-landing-zone"
    UPDATE_LANDING_ZONE = "update-landing-zone"
    ENABLE_BASELINE = "enable-baseline"
    CREATE_POLICY = "create-policy"
    UPDATE_POLICY = "update-policy"
    ATTACH_POLICY = "attach-policy"
    CREATE_PERMISSION_SET = "create-permission-set"
    UPDATE_PERMISSION_SET = "update-permission-set"
    CREATE_GROUP = "create-group"
    ADD_MEMBER = "add-member"
    ASSIGN = "assign"


class Mark(StrEnum):
    """Things to know before approving a step (ORG-04)."""

    IRREVERSIBLE = "irreversible"
    BILLABLE = "billable"
    SLOW = "slow"
    LOOSENS = "loosens"


MARKS: dict[Action, tuple[Mark, ...]] = {
    Action.DISABLE_CONFIG_ACCESS: (Mark.LOOSENS,),
    Action.CREATE_ACCOUNT: (Mark.IRREVERSIBLE,),
    Action.CREATE_LANDING_ZONE: (Mark.BILLABLE, Mark.SLOW),
    Action.UPDATE_LANDING_ZONE: (Mark.BILLABLE, Mark.SLOW),
    Action.ENABLE_BASELINE: (Mark.BILLABLE, Mark.SLOW),
}


@dataclass(frozen=True, slots=True)
class Step:
    stage: Stage
    action: Action
    target: str
    detail: str = ""

    @property
    def marks(self) -> tuple[Mark, ...]:
        return MARKS.get(self.action, ())

    @property
    def summary(self) -> str:
        return t(f"org.step.{self.action}", target=self.target, detail=self.detail)


@dataclass(frozen=True, slots=True)
class Problem:
    """Something that stops the stage from being applied."""

    stage: Stage
    message: str


@dataclass(slots=True)
class OrgPlan:
    steps: list[Step] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    unmanaged: list[str] = field(default_factory=list)

    def add(self, stage: Stage, action: Action, target: str, detail: str = "") -> None:
        self.steps.append(Step(stage, action, target, detail))

    def block(self, stage: Stage, key: str, **params: object) -> None:
        self.problems.append(Problem(stage, t(key, **params)))


def account_id(name: str, definition: OrgDefinition, state: OrgState) -> str | None:
    """The ID of a defined account, or None while it does not exist."""
    if name == MANAGEMENT:
        return state.management_account_id
    email = next(account.email for account in definition.accounts if account.name == name)
    found = state.account_by_email(email)
    return found.id if found is not None else None


def target_id(target: str, definition: OrgDefinition, state: OrgState) -> str | None:
    """The ID behind an SCP target, or None while it does not exist."""
    if target.startswith(ACCOUNT_TARGET):
        return account_id(target.removeprefix(ACCOUNT_TARGET), definition, state)
    return state.container_id(target)


def landing_zone_manifest(zone: LandingZone, log_archive_id: str, audit_id: str) -> dict[str, Any]:
    """The landing zone 4.0 manifest. Every ``enabled`` flag is mandatory in 4.0."""

    def buckets() -> dict[str, Any]:
        return {
            "loggingBucket": {"retentionDays": zone.retention.logs_days},
            "accessLoggingBucket": {"retentionDays": zone.retention.access_logs_days},
        }

    return {
        "governedRegions": list(zone.governed_regions),
        "centralizedLogging": {
            "accountId": log_archive_id,
            "enabled": True,
            "configurations": buckets(),
        },
        "config": {"accountId": audit_id, "enabled": True, "configurations": buckets()},
        "securityRoles": {"accountId": audit_id, "enabled": True},
        "accessManagement": {"enabled": zone.manage_identity_center},
        "backup": {"enabled": False},
    }


def _covers(live: Any, wanted: Any) -> bool:
    """True if every wanted value is present. AWS may return more keys than were sent."""
    if isinstance(wanted, dict):
        return isinstance(live, dict) and all(
            key in live and _covers(live[key], value) for key, value in wanted.items()
        )
    if isinstance(wanted, list):
        return isinstance(live, list) and sorted(live) == sorted(wanted)
    if isinstance(wanted, int) and not isinstance(wanted, bool):
        try:
            return float(live) == wanted  # documents can come back as decimals or strings
        except TypeError, ValueError:
            return False
    return bool(live == wanted)


def build_plan(
    definition: OrgDefinition, state: OrgState, stages: Collection[Stage] | None = None
) -> OrgPlan:
    plan = OrgPlan()
    _plan_organization(definition, state, plan)
    _plan_ous(definition, state, plan)
    _plan_accounts(definition, state, plan)
    if definition.landing_zone is not None:
        _plan_landing_zone(definition, definition.landing_zone, state, plan)
        _plan_baselines(definition, state, plan)
    _plan_policies(definition, state, plan)
    if definition.identity_center is not None:
        _plan_identity_center(definition, definition.identity_center, state, plan)
    _find_unmanaged(definition, state, plan)
    if stages:
        plan.steps = [step for step in plan.steps if step.stage in stages]
        plan.problems = [problem for problem in plan.problems if problem.stage in stages]
        _check_prerequisites(definition, state, plan, stages)
    return plan


def _plan_organization(definition: OrgDefinition, state: OrgState, plan: OrgPlan) -> None:
    if definition.service_control_policies and not state.scp_enabled:
        plan.add(Stage.ORGANIZATION, Action.ENABLE_SCP, ROOT)
    if (
        definition.landing_zone is not None
        and state.landing_zone is None
        and CONFIG_PRINCIPAL in state.trusted_services
    ):
        plan.add(Stage.ORGANIZATION, Action.DISABLE_CONFIG_ACCESS, CONFIG_PRINCIPAL)


def _plan_ous(definition: OrgDefinition, state: OrgState, plan: OrgPlan) -> None:
    for ou in _parents_first(definition):
        if ou.path not in state.ous:
            plan.add(Stage.OU, Action.CREATE_OU, ou.path)


def _parents_first(definition: OrgDefinition) -> list[Any]:
    return sorted(definition.organizational_units, key=lambda ou: ou.path.count("/"))


def _plan_accounts(definition: OrgDefinition, state: OrgState, plan: OrgPlan) -> None:
    stage = Stage.ACCOUNT
    for wanted in definition.accounts:
        live = state.account_by_email(wanted.email)
        if live is None:
            if wanted.name in state.pending_accounts:
                plan.block(stage, "org.problem.account_pending", name=wanted.name)
                continue
            plan.add(stage, Action.CREATE_ACCOUNT, wanted.name, wanted.email)
            if wanted.ou != ROOT:
                plan.add(stage, Action.MOVE_ACCOUNT, wanted.name, f"{ROOT} -> {wanted.ou}")
            continue
        if live.id == state.management_account_id:
            plan.block(stage, "org.problem.management_account", name=wanted.name)
            continue
        if not live.active:
            plan.block(
                stage,
                "org.problem.account_closed",
                name=wanted.name,
                email=wanted.email,
                status=live.status,
            )
            continue
        if live.ou != wanted.ou:
            plan.add(stage, Action.MOVE_ACCOUNT, wanted.name, f"{live.ou} -> {wanted.ou}")
        changed = {k: v for k, v in wanted.tags.items() if live.tags.get(k) != v}
        if changed:
            detail = ", ".join(f"{key}={value}" for key, value in sorted(changed.items()))
            plan.add(stage, Action.TAG_ACCOUNT, wanted.name, detail)


def _plan_landing_zone(
    definition: OrgDefinition, zone: LandingZone, state: OrgState, plan: OrgPlan
) -> None:
    stage = Stage.LANDING_ZONE
    for role in SERVICE_ROLES:
        if role not in state.service_roles:
            plan.add(stage, Action.CREATE_SERVICE_ROLE, role)
    regions = ", ".join(zone.governed_regions)
    live = state.landing_zone
    if live is None:
        if state.stale_log_group:
            plan.block(stage, "org.problem.stale_log_group")
        plan.add(stage, Action.CREATE_LANDING_ZONE, zone.version, regions)
        return
    if live.status != "ACTIVE":
        plan.block(stage, "org.problem.landing_zone_status", status=live.status)
        return
    log_archive = account_id(zone.log_archive_account, definition, state)
    audit = account_id(zone.audit_account, definition, state)
    same = (
        log_archive is not None
        and audit is not None
        and live.version == zone.version
        and _covers(live.manifest, landing_zone_manifest(zone, log_archive, audit))
        and (AUTO_ENROLL in live.remediation_types) == zone.auto_enroll
    )
    if not same:
        detail = f"{live.version} -> {zone.version}, {regions}"
        plan.add(stage, Action.UPDATE_LANDING_ZONE, zone.version, detail)


def _plan_baselines(definition: OrgDefinition, state: OrgState, plan: OrgPlan) -> None:
    for ou in _parents_first(definition):
        if not ou.governed:
            continue
        enabled = state.baseline_on(ou.path)
        if enabled is None:
            plan.add(Stage.BASELINE, Action.ENABLE_BASELINE, ou.path)
        elif enabled[1] != "SUCCEEDED":
            plan.block(Stage.BASELINE, "org.problem.baseline_status", ou=ou.path, status=enabled[1])


def _plan_policies(definition: OrgDefinition, state: OrgState, plan: OrgPlan) -> None:
    for wanted in definition.service_control_policies:
        live = state.policies.get(wanted.name)
        if live is not None and live.aws_managed:
            plan.block(Stage.POLICY, "org.problem.aws_managed_policy", name=wanted.name)
            continue
        if live is None:
            plan.add(Stage.POLICY, Action.CREATE_POLICY, wanted.name)
        elif live.document != wanted.document() or live.description != wanted.description:
            plan.add(Stage.POLICY, Action.UPDATE_POLICY, wanted.name)
        attached = live.target_ids if live is not None else set()
        for target in wanted.targets:
            if target_id(target, definition, state) not in attached:
                plan.add(Stage.POLICY, Action.ATTACH_POLICY, wanted.name, target)


def _plan_identity_center(
    definition: OrgDefinition, wanted: IdentityCenter, state: OrgState, plan: OrgPlan
) -> None:
    stage = Stage.IDENTITY_CENTER
    live = state.identity_center
    if live is None:
        plan.block(stage, "org.problem.no_identity_center", region=definition.home_region)
        return
    for item in wanted.permission_sets:
        current = live.permission_sets.get(item.name)
        policies = ", ".join(arn.rpartition("/")[2] for arn in item.managed_policies)
        if current is None:
            plan.add(stage, Action.CREATE_PERMISSION_SET, item.name, policies)
        elif (
            current.description != item.description
            or current.session_duration != item.session_duration
            or not set(item.managed_policies) <= current.managed_policies
        ):
            plan.add(stage, Action.UPDATE_PERMISSION_SET, item.name, policies)
    for group in wanted.groups:
        existing = live.groups.get(group.name)
        if existing is None:
            plan.add(stage, Action.CREATE_GROUP, group.name)
        for member in group.members:
            user_id = live.users.get(member)
            if user_id is None:
                plan.block(stage, "org.problem.unknown_user", user=member, group=group.name)
            elif existing is None or user_id not in existing.member_ids:
                plan.add(stage, Action.ADD_MEMBER, group.name, member)
    for item_ in wanted.assignments:
        assigned_group = live.groups.get(item_.group)
        permission_set = live.permission_sets.get(item_.permission_set)
        for name in item_.accounts:
            key = (
                assigned_group.id if assigned_group else "",
                permission_set.arn if permission_set else "",
                account_id(name, definition, state) or "",
            )
            if key not in live.assignments:
                plan.add(stage, Action.ASSIGN, item_.group, f"{item_.permission_set} @ {name}")


def _check_prerequisites(
    definition: OrgDefinition, state: OrgState, plan: OrgPlan, stages: Collection[Stage]
) -> None:
    """With --stage, refuse a step whose earlier stage is neither done nor selected."""
    ordered = list(Stage)
    missing: dict[Stage, None] = {}
    full = build_plan(definition, state)
    pending = {step.stage for step in full.steps} | {p.stage for p in full.problems}
    needs: dict[Stage, tuple[Stage, ...]] = {
        Stage.ACCOUNT: (Stage.OU,),
        Stage.LANDING_ZONE: (Stage.ORGANIZATION, Stage.OU, Stage.ACCOUNT),
        Stage.BASELINE: (Stage.OU, Stage.LANDING_ZONE),
        Stage.POLICY: (Stage.ORGANIZATION, Stage.OU, Stage.ACCOUNT),
        Stage.IDENTITY_CENTER: (Stage.ACCOUNT,),
    }
    for stage in {step.stage for step in plan.steps}:
        for needed in needs.get(stage, ()):
            if needed in pending and needed not in stages:
                missing[needed] = None
    for needed in sorted(missing, key=ordered.index):
        plan.block(needed, "org.problem.stage_needed", name=needed.value)


def _find_unmanaged(definition: OrgDefinition, state: OrgState, plan: OrgPlan) -> None:
    """Report, never remove (ORG-09). Names created by AWS Control Tower are left out."""
    paths = {ou.path for ou in definition.organizational_units}
    emails = {account.email.lower() for account in definition.accounts}
    names = {policy.name for policy in definition.service_control_policies}
    found = [f"ou: {path}" for path in state.ous if path not in paths]
    found += [
        f"account: {account.name} ({account.id})"
        for account in state.accounts
        if account.active
        and account.id != state.management_account_id
        and account.email.lower() not in emails
    ]
    found += [
        f"scp: {policy.name}"
        for policy in state.policies.values()
        if policy.custom and policy.name not in names
    ]
    for wanted in definition.service_control_policies:
        live = state.policies.get(wanted.name)
        if live is not None:
            ids = {target_id(target, definition, state) for target in wanted.targets}
            found += [f"scp target: {wanted.name} @ {x}" for x in sorted(live.target_ids - ids)]
    if definition.identity_center is not None and state.identity_center is not None:
        found += _unmanaged_identity_center(definition, definition.identity_center, state)
    plan.unmanaged = found


def _unmanaged_identity_center(
    definition: OrgDefinition, wanted: IdentityCenter, state: OrgState
) -> list[str]:
    live = state.identity_center
    assert live is not None
    sets = {item.name: item for item in wanted.permission_sets}
    groups = {group.name: group for group in wanted.groups}
    found: list[str] = []
    for name, permission_set in live.permission_sets.items():
        if name not in sets:
            found.append(f"permission set: {name}")
            continue
        extra = permission_set.managed_policies - set(sets[name].managed_policies)
        found += [f"permission set policy: {name} / {arn}" for arn in sorted(extra)]
    users = {user_id: name for name, user_id in live.users.items()}
    for name, group in live.groups.items():
        if name not in groups:
            found.append(f"group: {name}")
            continue
        for member_id in sorted(group.member_ids):
            member = users.get(member_id, member_id)
            if member not in groups[name].members:
                found.append(f"group member: {name} / {member}")
    expected = {
        (item.group, item.permission_set, account_id(name, definition, state))
        for item in wanted.assignments
        for name in item.accounts
    }
    group_names = {group.id: name for name, group in live.groups.items()}
    set_names = {item.arn: name for name, item in live.permission_sets.items()}
    for group_id, arn, account in sorted(live.assignments):
        group_name, set_name = group_names.get(group_id, group_id), set_names.get(arn, arn)
        if group_name in groups and (group_name, set_name, account) not in expected:
            found.append(f"assignment: {group_name} / {set_name} @ {account}")
    return found
