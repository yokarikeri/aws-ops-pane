"""Planning is pure: states are built by hand."""

import pytest

from aws_ops_pane.org.definition import parse_definition
from aws_ops_pane.org.inventory import (
    CONFIG_PRINCIPAL,
    SERVICE_ROLES,
    AccountState,
    IdentityCenterState,
    LandingZoneState,
    OrgState,
    OuState,
    PermissionSetState,
    PolicyState,
)
from aws_ops_pane.org.plan import (
    AUTO_ENROLL,
    Action,
    Mark,
    OrgPlan,
    Stage,
    build_plan,
    landing_zone_manifest,
)
from tests.org.helpers import MANAGEMENT_ID, OU_BASELINE_ARN, ZONE_ARN, definition, template


def empty_state() -> OrgState:
    return OrgState(
        organization_id="o-example",
        management_account_id=MANAGEMENT_ID,
        root_id="r-abcd",
        accounts=[AccountState(MANAGEMENT_ID, "main", "main@example.com", "ACTIVE", "Root")],
        trusted_services={CONFIG_PRINCIPAL},
        policies={"FullAWSAccess": PolicyState("p-1", "FullAWSAccess", "", None, set(), True)},
        identity_center=IdentityCenterState("arn:aws:sso:::instance/ssoins-1", "d-1"),
    )


def with_accounts() -> OrgState:
    state = empty_state()
    for index, ou in enumerate(definition().organizational_units):
        state.ous[ou.path] = OuState(ou.path, f"ou-{index}", f"arn:ou-{index}")
    for index, account in enumerate(definition().accounts):
        state.accounts.append(
            AccountState(
                f"{index}" * 12, account.name, account.email, "ACTIVE", account.ou,
                dict(account.tags),
            )
        )  # fmt: skip
    return state


def with_landing_zone() -> OrgState:
    state = with_accounts()
    wanted = definition().landing_zone
    assert wanted is not None
    manifest = landing_zone_manifest(wanted, "0" * 12, "1" * 12)
    manifest["governedRegions"].reverse()
    manifest["addedByAws"] = True
    state.landing_zone = LandingZoneState(ZONE_ARN, "4.0", "ACTIVE", manifest, (AUTO_ENROLL,))
    state.service_roles = set(SERVICE_ROLES)
    state.baselines = {"AWSControlTowerBaseline": OU_BASELINE_ARN}
    return state


def actions(plan: OrgPlan) -> list[tuple[Action, str]]:
    return [(step.action, step.target) for step in plan.steps]


def messages(plan: OrgPlan) -> str:
    return "\n".join(problem.message for problem in plan.problems)


def test_everything_is_planned_in_order() -> None:  # ORG-03
    plan = build_plan(definition(), empty_state())
    assert plan.problems == []
    stages = [step.stage for step in plan.steps]
    assert stages == sorted(stages, key=list(Stage).index)
    assert set(stages) == set(Stage)
    found = actions(plan)
    assert found.index((Action.CREATE_OU, "Workloads")) < found.index(
        (Action.CREATE_OU, "Workloads/Prod")
    )
    assert found.index((Action.CREATE_ACCOUNT, "Audit")) < found.index(
        (Action.MOVE_ACCOUNT, "Audit")
    )
    assert (Action.DISABLE_CONFIG_ACCESS, CONFIG_PRINCIPAL) in found
    assert (Action.ENABLE_BASELINE, "Suspended") not in found


def test_marks() -> None:  # ORG-04
    plan = build_plan(definition(), empty_state())
    marks = {step.action: step.marks for step in plan.steps}
    assert marks[Action.CREATE_ACCOUNT] == (Mark.IRREVERSIBLE,)
    assert Mark.BILLABLE in marks[Action.CREATE_LANDING_ZONE]
    assert Mark.LOOSENS in marks[Action.DISABLE_CONFIG_ACCESS]


def test_existing_landing_zone_is_compared_loosely() -> None:  # ORG-03
    plan = build_plan(definition(), with_landing_zone())
    assert not [step for step in plan.steps if step.stage is Stage.LANDING_ZONE]
    # Trusted access for AWS Config belongs to the landing zone once it exists.
    assert not [step for step in plan.steps if step.stage is Stage.ORGANIZATION]


@pytest.mark.parametrize("change", ["retention", "enroll", "version"])
def test_landing_zone_changes_are_detected(change: str) -> None:  # ORG-03
    state = with_landing_zone()
    assert state.landing_zone is not None
    if change == "retention":
        logging = state.landing_zone.manifest["centralizedLogging"]
        logging["configurations"]["loggingBucket"]["retentionDays"] = 60
    elif change == "enroll":
        state.landing_zone.remediation_types = ()
    else:
        state.landing_zone.version = "3.3"
    assert (Action.UPDATE_LANDING_ZONE, "4.0") in actions(build_plan(definition(), state))


def test_numbers_from_documents_may_be_strings_or_floats() -> None:  # ORG-03
    state = with_landing_zone()
    assert state.landing_zone is not None
    for section, value in (("centralizedLogging", "365"), ("config", 365.0)):
        buckets = state.landing_zone.manifest[section]["configurations"]
        buckets["loggingBucket"]["retentionDays"] = value
    plan = build_plan(definition(), state)
    assert (Action.UPDATE_LANDING_ZONE, "4.0") not in actions(plan)


def test_landing_zone_in_progress_blocks() -> None:  # ORG-07
    state = with_landing_zone()
    assert state.landing_zone is not None
    state.landing_zone.status = "PROCESSING"
    plan = build_plan(definition(), state)
    assert "PROCESSING" in messages(plan)
    assert Stage.LANDING_ZONE not in {step.stage for step in plan.steps}


def test_baseline_in_progress_blocks() -> None:  # ORG-07
    state = with_landing_zone()
    key = (OU_BASELINE_ARN, state.ous["Sandbox"].arn)
    state.enabled_baselines[key] = ("arn", "UNDER_CHANGE")
    plan = build_plan(definition(), state)
    assert "Sandbox" in messages(plan)
    assert (Action.ENABLE_BASELINE, "Sandbox") not in actions(plan)


def test_leftover_log_group_blocks() -> None:  # ORG-11
    state = empty_state()
    state.stale_log_group = True
    assert "CloudTrailLogs" in messages(build_plan(definition(), state))


def test_closed_pending_and_management_accounts_block() -> None:  # ORG-03, ORG-07
    state = with_accounts()
    state.accounts[1].status = "CLOSED"
    state.accounts.pop(2)
    state.pending_accounts = {"Audit"}
    state.management_account_id = state.accounts[2].id
    plan = build_plan(definition(), state)
    text = messages(plan)
    assert "state CLOSED" in text
    assert "still being created" in text
    assert "management account" in text
    assert Action.CREATE_ACCOUNT not in {step.action for step in plan.steps}


def test_account_drift() -> None:  # ORG-03
    state = with_accounts()
    account = state.account_by_email("OPS+aop-verify@example.com")
    assert account is not None
    account.ou = "Root"
    account.tags = {"Product": "old", "Extra": "kept"}
    details = {
        step.action: step.detail
        for step in build_plan(definition(), state).steps
        if step.stage is Stage.ACCOUNT
    }
    assert details == {
        Action.MOVE_ACCOUNT: "Root -> Sandbox",
        Action.TAG_ACCOUNT: "Environment=Sandbox, Product=aws-ops-pane",
    }


def test_policy_drift() -> None:  # ORG-03
    state = with_accounts()
    wanted = definition().service_control_policies[0]
    policy = PolicyState("p-9", wanted.name, wanted.description, wanted.document(), {"r-abcd"})
    state.policies[wanted.name] = policy

    def about() -> list[Action]:
        steps = build_plan(definition(), state).steps
        return [step.action for step in steps if step.target == wanted.name]

    assert about() == []
    policy.document = {"Version": "2012-10-17", "Statement": []}
    policy.target_ids = set()
    assert about() == [Action.UPDATE_POLICY, Action.ATTACH_POLICY]


def test_unknown_user_and_missing_identity_center_block() -> None:  # ORG-01, ORG-03
    wanted = parse_definition(template().replace("members: []", "members: [alice]"))
    state = empty_state()
    assert "alice" in messages(build_plan(wanted, state))
    state.identity_center = None
    assert "IAM Identity Center" in messages(build_plan(wanted, state))


def test_unmanaged_things_are_reported_not_removed() -> None:  # ORG-09
    state = with_accounts()
    state.ous["Legacy"] = OuState("Legacy", "ou-x", "arn:ou-x")
    state.accounts.append(AccountState("9" * 12, "old", "old@example.com", "ACTIVE", "Root"))
    state.accounts.append(AccountState("8" * 12, "gone", "gone@example.com", "CLOSED", "Root"))
    state.policies["mine"] = PolicyState("p-5", "mine", "", {})
    state.policies["aws-guardrails-abc"] = PolicyState("p-6", "aws-guardrails-abc", "", {})
    assert state.identity_center is not None
    state.identity_center.permission_sets["Old"] = PermissionSetState("Old", "arn:ps", "", "PT1H")
    assert build_plan(definition(), state).unmanaged == [
        "ou: Legacy",
        f"account: old ({'9' * 12})",
        "scp: mine",
        "permission set: Old",
    ]


def test_stage_selection_needs_its_prerequisites() -> None:  # ORG-08
    state = empty_state()
    plan = build_plan(definition(), state, [Stage.OU])
    assert {step.stage for step in plan.steps} == {Stage.OU}
    assert plan.problems == []
    plan = build_plan(definition(), state, [Stage.ACCOUNT, Stage.LANDING_ZONE])
    assert [problem.stage for problem in plan.problems] == [Stage.ORGANIZATION, Stage.OU]
    chosen = [Stage.ORGANIZATION, Stage.OU, Stage.ACCOUNT, Stage.LANDING_ZONE]
    assert build_plan(definition(), state, chosen).problems == []


def test_without_a_landing_zone() -> None:  # ORG-03
    text = template()
    head, _, rest = text.partition("# Remove this section")
    policies = rest[rest.index("# targets:") :]
    wanted = parse_definition((head + policies).replace("    governed: true\n", ""))
    stages = {step.stage for step in build_plan(wanted, empty_state()).steps}
    assert stages == {Stage.OU, Stage.ACCOUNT, Stage.POLICY, Stage.IDENTITY_CENTER}
