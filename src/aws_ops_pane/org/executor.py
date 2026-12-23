"""Carry out the steps of a plan, one at a time (ORG-07)."""

import json
import time
from collections.abc import Callable
from typing import Any

from aws_ops_pane.core.errors import AppError
from aws_ops_pane.core.i18n import t
from aws_ops_pane.org.definition import Account, OrgDefinition, PermissionSet, ServiceControlPolicy
from aws_ops_pane.org.inventory import (
    ACTIVE,
    ADMIN_ROLE,
    IDENTITY_CENTER_BASELINE,
    OU_BASELINE,
    SCP,
    SERVICE_ROLE_PATH,
    AccountState,
    Api,
    GroupState,
    IdentityCenterState,
    OrgState,
    OuState,
    PermissionSetState,
    PolicyState,
    read_baselines,
    read_landing_zone,
    tag_list,
)
from aws_ops_pane.org.plan import (
    AUTO_ENROLL,
    Action,
    Step,
    account_id,
    landing_zone_manifest,
    target_id,
)

# Landing zone version -> version of AWSControlTowerBaseline that goes with it.
BASELINE_VERSIONS = {"4.0": "5.0"}

_POLICY_PREFIX = "arn:aws:iam::aws:policy/service-role/"
_ROLE_SERVICES = {
    ADMIN_ROLE: "controltower.amazonaws.com",
    "AWSControlTowerCloudTrailRole": "cloudtrail.amazonaws.com",
    "AWSControlTowerStackSetRole": "cloudformation.amazonaws.com",
}
_ROLE_MANAGED_POLICIES = {
    ADMIN_ROLE: ("AWSControlTowerServiceRolePolicy",),
    "AWSControlTowerCloudTrailRole": ("AWSControlTowerCloudTrailRolePolicy",),
}
_ROLE_INLINE_POLICIES: dict[str, tuple[str, dict[str, str]]] = {
    ADMIN_ROLE: (
        "AWSControlTowerAdminPolicy",
        {"Effect": "Allow", "Action": "ec2:DescribeAvailabilityZones", "Resource": "*"},
    ),
    "AWSControlTowerStackSetRole": (
        "AWSControlTowerStackSetRolePolicy",
        {
            "Effect": "Allow",
            "Action": "sts:AssumeRole",
            "Resource": "arn:aws:iam::*:role/AWSControlTowerExecution",
        },
    ),
}


class StepFailedError(AppError):
    """An asynchronous operation ended in failure."""


class StepTimeoutError(AppError):
    """An asynchronous operation is still running after the waiting limit."""


def _document(statement: dict[str, Any]) -> str:
    return json.dumps({"Version": "2012-10-17", "Statement": [statement]})


class Executor:
    """Resolves names to IDs at run time and keeps ``state`` up to date as it goes."""

    def __init__(
        self,
        api: Api,
        definition: OrgDefinition,
        state: OrgState,
        *,
        progress: Callable[[str], None] = lambda _text: None,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.api = api
        self.definition = definition
        self.state = state
        self._progress = progress
        self._sleep = sleep or time.sleep  # looked up here so that tests can replace it
        self._clock = clock
        self._roles_created = False
        self._handlers: dict[Action, Callable[[Step], None]] = {
            Action.ENABLE_SCP: self._enable_scp,
            Action.DISABLE_CONFIG_ACCESS: self._disable_config_access,
            Action.CREATE_OU: self._create_ou,
            Action.CREATE_ACCOUNT: self._create_account,
            Action.MOVE_ACCOUNT: self._move_account,
            Action.TAG_ACCOUNT: self._tag_account,
            Action.CREATE_SERVICE_ROLE: self._create_service_role,
            Action.CREATE_LANDING_ZONE: self._create_landing_zone,
            Action.UPDATE_LANDING_ZONE: self._update_landing_zone,
            Action.ENABLE_BASELINE: self._enable_baseline,
            Action.CREATE_POLICY: self._create_policy,
            Action.UPDATE_POLICY: self._update_policy,
            Action.ATTACH_POLICY: self._attach_policy,
            Action.CREATE_PERMISSION_SET: self._create_permission_set,
            Action.UPDATE_PERMISSION_SET: self._update_permission_set,
            Action.CREATE_GROUP: self._create_group,
            Action.ADD_MEMBER: self._add_member,
            Action.ASSIGN: self._assign,
        }

    def run(self, step: Step) -> None:
        """Perform one step. Raises ``AppError`` if it fails."""
        self._handlers[step.action](step)

    # --- waiting -------------------------------------------------------------------------

    def _wait(
        self,
        read: Callable[[], tuple[str, str]],
        *,
        minutes: float,
        interval: float,
        hint: str,
    ) -> None:
        """Poll ``read`` -> (status, message) until it leaves IN_PROGRESS."""
        started = self._clock()
        while True:
            status, message = read()
            if status == "SUCCEEDED":
                return
            if status != "IN_PROGRESS":
                raise StepFailedError(f"{status}: {message}" if message else status)
            elapsed = self._clock() - started
            if elapsed > minutes * 60:
                raise StepTimeoutError(t("org.error.timeout", minutes=int(minutes), hint=hint))
            self._progress(t("org.progress.waiting", minutes=int(elapsed // 60)))
            self._sleep(interval)

    # --- names to things -----------------------------------------------------------------

    def _need(self, value: str | None, what: str) -> str:
        if value is None:
            raise AppError(t("org.error.not_found", what=what))
        return value

    def _account_id(self, name: str) -> str:
        return self._need(account_id(name, self.definition, self.state), name)

    def _account_definition(self, name: str) -> Account:
        return next(item for item in self.definition.accounts if item.name == name)

    def _policy_definition(self, name: str) -> ServiceControlPolicy:
        return next(p for p in self.definition.service_control_policies if p.name == name)

    def _permission_set_definition(self, name: str) -> PermissionSet:
        assert self.definition.identity_center is not None
        return next(p for p in self.definition.identity_center.permission_sets if p.name == name)

    @property
    def _idc(self) -> IdentityCenterState:
        assert self.state.identity_center is not None
        return self.state.identity_center

    # --- organization, OUs, accounts -----------------------------------------------------

    def _enable_scp(self, step: Step) -> None:
        self.api.call(
            "organizations", "enable_policy_type", RootId=self.state.root_id, PolicyType=SCP
        )
        self.state.scp_enabled = True

    def _disable_config_access(self, step: Step) -> None:
        self.api.call("organizations", "disable_aws_service_access", ServicePrincipal=step.target)
        self.state.trusted_services.discard(step.target)

    def _create_ou(self, step: Step) -> None:
        ou = next(o for o in self.definition.organizational_units if o.path == step.target)
        parent = self._need(self.state.container_id(ou.parent), ou.parent)
        unit = self.api.call(
            "organizations", "create_organizational_unit", ParentId=parent, Name=ou.name
        )["OrganizationalUnit"]
        self.state.ous[ou.path] = OuState(ou.path, unit["Id"], unit["Arn"])

    def _create_account(self, step: Step) -> None:
        wanted = self._account_definition(step.target)
        params: dict[str, Any] = {
            "Email": wanted.email,
            "AccountName": wanted.name,
            "IamUserAccessToBilling": "DENY",
        }
        if wanted.tags:
            params["Tags"] = tag_list(wanted.tags)
        status = self.api.call("organizations", "create_account", **params)["CreateAccountStatus"]

        def read() -> tuple[str, str]:
            nonlocal status
            status = self.api.call(
                "organizations",
                "describe_create_account_status",
                CreateAccountRequestId=status["Id"],
            )["CreateAccountStatus"]
            return status["State"], status.get("FailureReason", "")

        self._wait(read, minutes=15, interval=10, hint="aws organizations list-accounts")
        self.state.accounts.append(
            AccountState(
                id=status["AccountId"],
                name=wanted.name,
                email=wanted.email,
                status=ACTIVE,
                ou="Root",
                tags=dict(wanted.tags),
            )
        )

    def _move_account(self, step: Step) -> None:
        wanted = self._account_definition(step.target)
        child = self._account_id(wanted.name)
        destination = self._need(self.state.container_id(wanted.ou), wanted.ou)
        source = next(self.api.pages("organizations", "list_parents", "Parents", ChildId=child))
        if source["Id"] != destination:
            self.api.call(
                "organizations",
                "move_account",
                AccountId=child,
                SourceParentId=source["Id"],
                DestinationParentId=destination,
            )
        live = self.state.account_by_email(wanted.email)
        assert live is not None
        live.ou = wanted.ou

    def _tag_account(self, step: Step) -> None:
        wanted = self._account_definition(step.target)
        self.api.call(
            "organizations",
            "tag_resource",
            ResourceId=self._account_id(wanted.name),
            Tags=tag_list(wanted.tags),
        )

    # --- AWS Control Tower ---------------------------------------------------------------

    def _create_service_role(self, step: Step) -> None:
        role = step.target
        trust = {
            "Effect": "Allow",
            "Principal": {"Service": _ROLE_SERVICES[role]},
            "Action": "sts:AssumeRole",
        }
        self.api.call(
            "iam",
            "create_role",
            RoleName=role,
            Path=SERVICE_ROLE_PATH,
            AssumeRolePolicyDocument=_document(trust),
        )
        self.state.service_roles.add(role)
        managed = _ROLE_MANAGED_POLICIES.get(role, ())
        zone = self.definition.landing_zone
        if role == ADMIN_ROLE and zone is not None and zone.manage_identity_center:
            managed = (*managed, "AWSControlTowerIdentityCenterManagementPolicy")
        for name in managed:
            self.api.call(
                "iam", "attach_role_policy", RoleName=role, PolicyArn=f"{_POLICY_PREFIX}{name}"
            )
        if role in _ROLE_INLINE_POLICIES:
            name, statement = _ROLE_INLINE_POLICIES[role]
            self.api.call(
                "iam",
                "put_role_policy",
                RoleName=role,
                PolicyName=name,
                PolicyDocument=_document(statement),
            )
        self._roles_created = True

    def _landing_zone_input(self) -> dict[str, Any]:
        zone = self.definition.landing_zone
        assert zone is not None
        return {
            "version": zone.version,
            "manifest": landing_zone_manifest(
                zone,
                self._account_id(zone.log_archive_account),
                self._account_id(zone.audit_account),
            ),
            "remediationTypes": [AUTO_ENROLL] if zone.auto_enroll else [],
        }

    def _create_landing_zone(self, step: Step) -> None:
        if self._roles_created:
            self._sleep(20)  # new IAM roles take a moment before they can be assumed
        created = self.api.call("controltower", "create_landing_zone", **self._landing_zone_input())
        self._finish_landing_zone(created["arn"], created["operationIdentifier"])

    def _update_landing_zone(self, step: Step) -> None:
        assert self.state.landing_zone is not None
        arn = self.state.landing_zone.arn
        updated = self.api.call(
            "controltower",
            "update_landing_zone",
            landingZoneIdentifier=arn,
            **self._landing_zone_input(),
        )
        self._finish_landing_zone(arn, updated["operationIdentifier"])

    def _finish_landing_zone(self, arn: str, operation: str) -> None:
        def read() -> tuple[str, str]:
            details = self.api.call(
                "controltower", "get_landing_zone_operation", operationIdentifier=operation
            )["operationDetails"]
            return details["status"], details.get("statusMessage", "")

        self._wait(
            read,
            minutes=120,
            interval=30,
            hint=f"aws controltower get-landing-zone-operation --operation-identifier {operation}",
        )
        self.state.landing_zone = read_landing_zone(self.api, arn)
        read_baselines(self.api, self.state)

    def _enable_baseline(self, step: Step) -> None:
        zone = self.definition.landing_zone
        assert zone is not None
        ou = self.state.ous[step.target]
        version = self._need(BASELINE_VERSIONS.get(zone.version), f"{OU_BASELINE} {zone.version}")
        params: dict[str, Any] = {}
        if zone.manage_identity_center:
            baseline = self.state.baselines.get(IDENTITY_CENTER_BASELINE)
            enabled = [
                arn
                for (item, _), (arn, _) in self.state.enabled_baselines.items()
                if item == baseline
            ]
            arn = self._need(enabled[0] if enabled else None, IDENTITY_CENTER_BASELINE)
            params["parameters"] = [{"key": "IdentityCenterEnabledBaselineArn", "value": arn}]
        operation = self.api.call(
            "controltower",
            "enable_baseline",
            baselineIdentifier=self._need(self.state.baselines.get(OU_BASELINE), OU_BASELINE),
            baselineVersion=version,
            targetIdentifier=ou.arn,
            **params,
        )["operationIdentifier"]

        def read() -> tuple[str, str]:
            details = self.api.call(
                "controltower", "get_baseline_operation", operationIdentifier=operation
            )["baselineOperation"]
            return details["status"], details.get("statusMessage", "")

        self._wait(
            read,
            minutes=60,
            interval=20,
            hint=f"aws controltower get-baseline-operation --operation-identifier {operation}",
        )

    # --- service control policies --------------------------------------------------------

    def _create_policy(self, step: Step) -> None:
        wanted = self._policy_definition(step.target)
        created = self.api.call(
            "organizations",
            "create_policy",
            Name=wanted.name,
            Description=wanted.description,
            Type=SCP,
            Content=wanted.content(),
        )["Policy"]["PolicySummary"]
        self.state.policies[wanted.name] = PolicyState(
            created["Id"], wanted.name, wanted.description, wanted.document()
        )

    def _update_policy(self, step: Step) -> None:
        wanted = self._policy_definition(step.target)
        self.api.call(
            "organizations",
            "update_policy",
            PolicyId=self.state.policies[wanted.name].id,
            Description=wanted.description,
            Content=wanted.content(),
        )

    def _attach_policy(self, step: Step) -> None:
        target = self._need(target_id(step.detail, self.definition, self.state), step.detail)
        policy = self.state.policies[step.target]
        self.api.call("organizations", "attach_policy", PolicyId=policy.id, TargetId=target)
        policy.target_ids.add(target)

    # --- IAM Identity Center -------------------------------------------------------------

    def _create_permission_set(self, step: Step) -> None:
        wanted = self._permission_set_definition(step.target)
        params: dict[str, Any] = {"Description": wanted.description} if wanted.description else {}
        created = self.api.call(
            "sso-admin",
            "create_permission_set",
            InstanceArn=self._idc.instance_arn,
            Name=wanted.name,
            SessionDuration=wanted.session_duration,
            **params,
        )["PermissionSet"]
        live = PermissionSetState(
            wanted.name, created["PermissionSetArn"], wanted.description, wanted.session_duration
        )
        self._idc.permission_sets[wanted.name] = live
        self._attach_managed_policies(wanted, live)

    def _attach_managed_policies(self, wanted: PermissionSet, live: PermissionSetState) -> None:
        for arn in wanted.managed_policies:
            if arn not in live.managed_policies:
                self.api.call(
                    "sso-admin",
                    "attach_managed_policy_to_permission_set",
                    InstanceArn=self._idc.instance_arn,
                    PermissionSetArn=live.arn,
                    ManagedPolicyArn=arn,
                )
                live.managed_policies.add(arn)

    def _update_permission_set(self, step: Step) -> None:
        wanted = self._permission_set_definition(step.target)
        live = self._idc.permission_sets[wanted.name]
        scope = {"InstanceArn": self._idc.instance_arn, "PermissionSetArn": live.arn}
        params: dict[str, Any] = {"Description": wanted.description} if wanted.description else {}
        self.api.call(
            "sso-admin",
            "update_permission_set",
            SessionDuration=wanted.session_duration,
            **scope,
            **params,
        )
        self._attach_managed_policies(wanted, live)
        # Accounts keep the old version until the set is provisioned again.
        status = self.api.call(
            "sso-admin", "provision_permission_set", TargetType="ALL_PROVISIONED_ACCOUNTS", **scope
        )["PermissionSetProvisioningStatus"]

        def read() -> tuple[str, str]:
            current = self.api.call(
                "sso-admin",
                "describe_permission_set_provisioning_status",
                InstanceArn=self._idc.instance_arn,
                ProvisionPermissionSetRequestId=status["RequestId"],
            )["PermissionSetProvisioningStatus"]
            return current["Status"], current.get("FailureReason", "")

        self._wait(read, minutes=10, interval=3, hint=t("org.hint.replan"))

    def _create_group(self, step: Step) -> None:
        assert self.definition.identity_center is not None
        wanted = next(g for g in self.definition.identity_center.groups if g.name == step.target)
        params = {"Description": wanted.description} if wanted.description else {}
        created = self.api.call(
            "identitystore",
            "create_group",
            IdentityStoreId=self._idc.store_id,
            DisplayName=wanted.name,
            **params,
        )
        self._idc.groups[wanted.name] = GroupState(wanted.name, created["GroupId"])

    def _add_member(self, step: Step) -> None:
        group = self._idc.groups[step.target]
        user_id = self._idc.users[step.detail]
        self.api.call(
            "identitystore",
            "create_group_membership",
            IdentityStoreId=self._idc.store_id,
            GroupId=group.id,
            MemberId={"UserId": user_id},
        )
        group.member_ids.add(user_id)

    def _assign(self, step: Step) -> None:
        set_name, _, account_name = step.detail.partition(" @ ")
        group = self._idc.groups[step.target]
        permission_set = self._idc.permission_sets[set_name]
        account = self._account_id(account_name)
        status = self.api.call(
            "sso-admin",
            "create_account_assignment",
            InstanceArn=self._idc.instance_arn,
            TargetId=account,
            TargetType="AWS_ACCOUNT",
            PermissionSetArn=permission_set.arn,
            PrincipalType="GROUP",
            PrincipalId=group.id,
        )["AccountAssignmentCreationStatus"]

        def read() -> tuple[str, str]:
            current = self.api.call(
                "sso-admin",
                "describe_account_assignment_creation_status",
                InstanceArn=self._idc.instance_arn,
                AccountAssignmentCreationRequestId=status["RequestId"],
            )["AccountAssignmentCreationStatus"]
            return current["Status"], current.get("FailureReason", "")

        self._wait(read, minutes=10, interval=3, hint=t("org.hint.replan"))
        self._idc.assignments.add((group.id, permission_set.arn, account))
