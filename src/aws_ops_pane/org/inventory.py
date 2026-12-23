"""Read the current state of the organization (ORG-02). Read-only API calls only."""

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.errors import map_exception
from aws_ops_pane.core.errors import AwsApiError
from aws_ops_pane.org.definition import ROOT

SCP = "SERVICE_CONTROL_POLICY"
CONFIG_PRINCIPAL = "config.amazonaws.com"
CLOUDTRAIL_LOG_GROUP = "aws-controltower/CloudTrailLogs"
SERVICE_ROLE_PATH = "/service-role/"
ADMIN_ROLE = "AWSControlTowerAdmin"
SERVICE_ROLES = (ADMIN_ROLE, "AWSControlTowerCloudTrailRole", "AWSControlTowerStackSetRole")
OU_BASELINE = "AWSControlTowerBaseline"
IDENTITY_CENTER_BASELINE = "IdentityCenterBaseline"
ACTIVE = "ACTIVE"
CONTROL_TOWER_POLICY_PREFIX = "aws-guardrails-"


@dataclass(slots=True)
class OuState:
    path: str
    id: str
    arn: str


@dataclass(slots=True)
class AccountState:
    id: str
    name: str
    email: str
    status: str
    ou: str
    tags: dict[str, str] = field(default_factory=dict)

    @property
    def active(self) -> bool:
        return self.status == ACTIVE


@dataclass(slots=True)
class PolicyState:
    id: str
    name: str
    description: str
    document: Any
    target_ids: set[str] = field(default_factory=set)
    aws_managed: bool = False

    @property
    def custom(self) -> bool:
        """Neither from AWS nor maintained by AWS Control Tower."""
        return not self.aws_managed and not self.name.startswith(CONTROL_TOWER_POLICY_PREFIX)


@dataclass(slots=True)
class LandingZoneState:
    arn: str
    version: str
    status: str
    manifest: dict[str, Any]
    remediation_types: tuple[str, ...] = ()
    drift: str = ""
    latest_version: str = ""


@dataclass(slots=True)
class PermissionSetState:
    name: str
    arn: str
    description: str
    session_duration: str
    managed_policies: set[str] = field(default_factory=set)


@dataclass(slots=True)
class GroupState:
    name: str
    id: str
    member_ids: set[str] = field(default_factory=set)


@dataclass(slots=True)
class IdentityCenterState:
    instance_arn: str
    store_id: str
    permission_sets: dict[str, PermissionSetState] = field(default_factory=dict)
    groups: dict[str, GroupState] = field(default_factory=dict)
    users: dict[str, str] = field(default_factory=dict)
    assignments: set[tuple[str, str, str]] = field(default_factory=set)
    """(group ID, permission set ARN, account ID)"""


@dataclass(slots=True)
class OrgState:
    organization_id: str
    management_account_id: str
    root_id: str
    scp_enabled: bool = True
    ous: dict[str, OuState] = field(default_factory=dict)
    accounts: list[AccountState] = field(default_factory=list)
    pending_accounts: set[str] = field(default_factory=set)
    trusted_services: set[str] = field(default_factory=set)
    policies: dict[str, PolicyState] = field(default_factory=dict)
    landing_zone: LandingZoneState | None = None
    baselines: dict[str, str] = field(default_factory=dict)
    """Name -> ARN of the baselines AWS Control Tower offers."""
    enabled_baselines: dict[tuple[str, str], tuple[str, str]] = field(default_factory=dict)
    """(baseline ARN, target ARN) -> (enabled baseline ARN, status)"""
    service_roles: set[str] = field(default_factory=set)
    stale_log_group: bool = False
    identity_center: IdentityCenterState | None = None

    def account_by_email(self, email: str) -> AccountState | None:
        wanted = email.lower()
        return next((a for a in self.accounts if a.email.lower() == wanted), None)

    def container_id(self, path: str) -> str | None:
        """The ID of Root or of an OU."""
        if path == ROOT:
            return self.root_id
        ou = self.ous.get(path)
        return ou.id if ou is not None else None

    def baseline_on(self, path: str) -> tuple[str, str] | None:
        ou = self.ous.get(path)
        baseline = self.baselines.get(OU_BASELINE)
        if ou is None or baseline is None:
            return None
        return self.enabled_baselines.get((baseline, ou.arn))


class Api:
    """Clients with errors mapped to application types."""

    def __init__(self, clients: ClientFactory) -> None:
        self._clients = clients

    def call(self, service: str, method: str, **params: Any) -> dict[str, Any]:
        try:
            result: dict[str, Any] = getattr(self._clients.client(service), method)(**params)
        except Exception as exc:
            raise map_exception(exc, service=service) from exc
        return result

    def pages(self, service: str, method: str, key: str, **params: Any) -> Iterator[Any]:
        try:
            paginator = self._clients.client(service).get_paginator(method)
            for page in paginator.paginate(**params):
                yield from page.get(key, [])
        except Exception as exc:
            raise map_exception(exc, service=service) from exc


def tag_list(tags: dict[str, str]) -> list[dict[str, str]]:
    return [{"Key": key, "Value": value} for key, value in sorted(tags.items())]


def read_state(api: Api, progress: Callable[[str], None] = lambda _section: None) -> OrgState:
    progress("organizations")
    organization = api.call("organizations", "describe_organization")["Organization"]
    root = next(api.pages("organizations", "list_roots", "Roots"))
    state = OrgState(
        organization_id=organization["Id"],
        management_account_id=organization["MasterAccountId"],
        root_id=root["Id"],
        scp_enabled=any(
            item["Type"] == SCP and item["Status"] == "ENABLED"
            for item in root.get("PolicyTypes", [])
        ),
    )
    _read_tree(api, state, state.root_id, "")
    state.accounts.sort(key=lambda account: account.name)
    state.pending_accounts = {
        str(item.get("AccountName", ""))
        for item in api.pages(
            "organizations",
            "list_create_account_status",
            "CreateAccountStatuses",
            States=["IN_PROGRESS"],
        )
    }
    state.trusted_services = {
        str(item["ServicePrincipal"])
        for item in api.pages(
            "organizations",
            "list_aws_service_access_for_organization",
            "EnabledServicePrincipals",
        )
    }
    if state.scp_enabled:
        _read_policies(api, state)
    progress("controltower")
    _read_control_tower(api, state)
    progress("identity-center")
    _read_identity_center(api, state)
    return state


def _read_tree(api: Api, state: OrgState, parent_id: str, parent_path: str) -> None:
    for item in api.pages(
        "organizations", "list_accounts_for_parent", "Accounts", ParentId=parent_id
    ):
        account = AccountState(
            id=item["Id"],
            name=item["Name"],
            email=item["Email"],
            status=str(item.get("State") or item["Status"]),
            ou=parent_path or ROOT,
        )
        if account.active:
            tags = api.pages(
                "organizations", "list_tags_for_resource", "Tags", ResourceId=account.id
            )
            account.tags = {tag["Key"]: tag["Value"] for tag in tags}
        state.accounts.append(account)
    units = list(
        api.pages(
            "organizations",
            "list_organizational_units_for_parent",
            "OrganizationalUnits",
            ParentId=parent_id,
        )
    )
    for unit in sorted(units, key=lambda item: str(item["Name"])):
        path = f"{parent_path}/{unit['Name']}" if parent_path else str(unit["Name"])
        state.ous[path] = OuState(path=path, id=unit["Id"], arn=unit["Arn"])
        _read_tree(api, state, unit["Id"], path)


def _read_policies(api: Api, state: OrgState) -> None:
    for item in api.pages("organizations", "list_policies", "Policies", Filter=SCP):
        policy = PolicyState(
            id=item["Id"],
            name=item["Name"],
            description=item.get("Description", ""),
            document=None,
            aws_managed=bool(item.get("AwsManaged")),
        )
        if not policy.aws_managed:
            detail = api.call("organizations", "describe_policy", PolicyId=policy.id)
            policy.document = json.loads(detail["Policy"]["Content"])
            policy.target_ids = {
                target["TargetId"]
                for target in api.pages(
                    "organizations", "list_targets_for_policy", "Targets", PolicyId=policy.id
                )
            }
        state.policies[policy.name] = policy


def _read_control_tower(api: Api, state: OrgState) -> None:
    for role in api.pages("iam", "list_roles", "Roles", PathPrefix=SERVICE_ROLE_PATH):
        if role["RoleName"] in SERVICE_ROLES:
            state.service_roles.add(role["RoleName"])
    zones = list(api.pages("controltower", "list_landing_zones", "landingZones"))
    if not zones:
        groups = api.pages(
            "logs", "describe_log_groups", "logGroups", logGroupNamePrefix=CLOUDTRAIL_LOG_GROUP
        )
        state.stale_log_group = any(g["logGroupName"] == CLOUDTRAIL_LOG_GROUP for g in groups)
        return
    state.landing_zone = read_landing_zone(api, zones[0]["arn"])
    read_baselines(api, state)


def read_landing_zone(api: Api, arn: str) -> LandingZoneState:
    zone = api.call("controltower", "get_landing_zone", landingZoneIdentifier=arn)["landingZone"]
    return LandingZoneState(
        arn=zone.get("arn", arn),
        version=zone["version"],
        status=zone.get("status", ""),
        manifest=zone.get("manifest") or {},
        remediation_types=tuple(zone.get("remediationTypes", [])),
        drift=zone.get("driftStatus", {}).get("status", ""),
        latest_version=zone.get("latestAvailableVersion", ""),
    )


def read_baselines(api: Api, state: OrgState) -> None:
    state.baselines = {
        item["name"]: item["arn"]
        for item in api.pages("controltower", "list_baselines", "baselines")
    }
    state.enabled_baselines = {
        (item["baselineIdentifier"], item["targetIdentifier"]): (
            item["arn"],
            item["statusSummary"].get("status", ""),
        )
        for item in api.pages("controltower", "list_enabled_baselines", "enabledBaselines")
    }


def _read_identity_center(api: Api, state: OrgState) -> None:
    instances = list(api.pages("sso-admin", "list_instances", "Instances"))
    owned = [i for i in instances if i.get("OwnerAccountId") in (None, state.management_account_id)]
    if not owned:
        return
    if len(owned) > 1:
        raise AwsApiError("more than one IAM Identity Center instance found")
    idc = IdentityCenterState(owned[0]["InstanceArn"], owned[0]["IdentityStoreId"])
    state.identity_center = idc
    arns = list(
        api.pages(
            "sso-admin", "list_permission_sets", "PermissionSets", InstanceArn=idc.instance_arn
        )
    )
    for arn in arns:
        scope = {"InstanceArn": idc.instance_arn, "PermissionSetArn": arn}
        item = api.call("sso-admin", "describe_permission_set", **scope)["PermissionSet"]
        idc.permission_sets[item["Name"]] = PermissionSetState(
            name=item["Name"],
            arn=arn,
            description=item.get("Description", ""),
            session_duration=item.get("SessionDuration", "PT1H"),
            managed_policies={
                policy["Arn"]
                for policy in api.pages(
                    "sso-admin",
                    "list_managed_policies_in_permission_set",
                    "AttachedManagedPolicies",
                    **scope,
                )
            },
        )
    store = {"IdentityStoreId": idc.store_id}
    idc.users = {
        user["UserName"]: user["UserId"]
        for user in api.pages("identitystore", "list_users", "Users", **store)
    }
    for item in api.pages("identitystore", "list_groups", "Groups", **store):
        group = GroupState(item["DisplayName"], item["GroupId"])
        group.member_ids = {
            member["MemberId"]["UserId"]
            for member in api.pages(
                "identitystore",
                "list_group_memberships",
                "GroupMemberships",
                GroupId=group.id,
                **store,
            )
        }
        idc.groups[group.name] = group
        for assigned in api.pages(
            "sso-admin",
            "list_account_assignments_for_principal",
            "AccountAssignments",
            InstanceArn=idc.instance_arn,
            PrincipalId=group.id,
            PrincipalType="GROUP",
        ):
            idc.assignments.add((group.id, assigned["PermissionSetArn"], assigned["AccountId"]))
