"""Reading and applying against moto, with a fake AWS Control Tower."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

from aws_ops_pane import cli
from aws_ops_pane.aws.context import AwsContext
from aws_ops_pane.core.errors import AppError
from aws_ops_pane.org import cli as org_cli
from aws_ops_pane.org.definition import OrgDefinition, parse_definition
from aws_ops_pane.org.executor import Executor, StepFailedError, StepTimeoutError
from aws_ops_pane.org.inventory import AccountState, OrgState, read_state
from aws_ops_pane.org.plan import Action, Stage, Step, build_plan
from tests.org.helpers import (
    MANAGEMENT_ID,
    OU_BASELINE_ARN,
    REGION,
    FakeClients,
    FakeControlTower,
    api,
    template,
)


@pytest.fixture
def organization(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("MOTO_IAM_LOAD_MANAGED_POLICIES", "true")
    with mock_aws():
        boto3.client("organizations", REGION).create_organization(FeatureSet="ALL")
        yield


def wanted_with_user() -> OrgDefinition:
    store = boto3.client("sso-admin", REGION).list_instances()["Instances"][0]["IdentityStoreId"]
    boto3.client("identitystore", REGION).create_user(
        IdentityStoreId=store,
        UserName="alice",
        DisplayName="Alice",
        Name={"GivenName": "A", "FamilyName": "B"},
    )
    return parse_definition(template().replace("members: []", "members: [alice]"))


def executor(
    definition: OrgDefinition, state: OrgState, tower: FakeControlTower, **options: Any
) -> Executor:
    return Executor(api(tower), definition, state, sleep=lambda _seconds: None, **options)


def test_apply_converges(organization: None) -> None:  # ORG-02, ORG-03, ORG-07
    tower = FakeControlTower()
    wanted = wanted_with_user()
    state = read_state(api(tower))
    plan = build_plan(wanted, state)
    assert plan.problems == []
    runner = executor(wanted, state, tower)
    for step in plan.steps:
        runner.run(step)

    again = build_plan(wanted, read_state(api(tower)))
    assert [step.summary for step in again.steps] == []
    assert again.problems == []

    created = tower.called("CreateLandingZone")[0]
    accounts = {account.name: account.id for account in state.accounts}
    assert created["manifest"]["centralizedLogging"]["accountId"] == accounts["Log Archive"]
    assert created["manifest"]["securityRoles"]["accountId"] == accounts["Audit"]
    assert created["remediationTypes"] == ["INHERITANCE_DRIFT"]
    baselines = tower.called("EnableBaseline")
    assert [item["targetIdentifier"] for item in baselines] == [
        state.ous[path].arn
        for path in ("Sandbox", "Workloads", "Policy Staging", "Workloads/Prod", "Workloads/SDLC")
    ]
    assert {item["baselineVersion"] for item in baselines} == {"5.0"}
    assert {item["baselineIdentifier"] for item in baselines} == {OU_BASELINE_ARN}


def test_failed_operation_stops(organization: None) -> None:  # ORG-07
    tower = FakeControlTower()
    wanted = parse_definition(template())
    state = read_state(api(tower))
    runner = executor(wanted, state, tower)
    for step in build_plan(wanted, state).steps:
        if step.action is Action.CREATE_LANDING_ZONE:
            break
        runner.run(step)
    tower.operation_statuses = ["IN_PROGRESS", "FAILED"]
    with pytest.raises(StepFailedError, match="message for FAILED"):
        runner.run(Step(Stage.LANDING_ZONE, Action.CREATE_LANDING_ZONE, "4.0"))


def test_waiting_has_a_limit(organization: None) -> None:  # ORG-07
    tower = FakeControlTower()
    wanted = parse_definition(template())
    state = read_state(api(tower))
    ticks = iter(range(0, 1_000_000, 1000))
    runner = executor(wanted, state, tower, clock=lambda: next(ticks))
    for step in build_plan(wanted, state).steps:
        if step.stage in (Stage.OU, Stage.ACCOUNT):
            runner.run(step)
    tower.operation_statuses = ["IN_PROGRESS"] * 100
    with pytest.raises(StepTimeoutError, match="get-landing-zone-operation"):
        runner.run(Step(Stage.LANDING_ZONE, Action.CREATE_LANDING_ZONE, "4.0"))


# --- command line --------------------------------------------------------------------------


@pytest.fixture
def command(
    organization: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, aws_config: Path
) -> Path:
    """A definition file, a profile, and connect() returning moto and the fake."""
    tower = FakeControlTower()

    def connect(
        profile: Any, region: str, settings: Any, *, read_only: bool = False
    ) -> tuple[FakeClients, AwsContext]:
        arn = f"arn:aws:sts::{MANAGEMENT_ID}:assumed-role/Admin/alice"
        context = AwsContext(profile.name, region, MANAGEMENT_ID, arn, read_only=read_only)
        return FakeClients(tower), context

    monkeypatch.setattr(org_cli, "connect", connect)
    monkeypatch.setattr("aws_ops_pane.org.executor.time.sleep", lambda _seconds: None)
    aws_config.write_text(f"[profile admin]\nregion = {REGION}\n")
    path = tmp_path / "org.yaml"
    path.write_text(template())
    return path


def records(tmp_path: Path) -> list[dict[str, Any]]:
    root = tmp_path / "xdg-data" / "aws-ops-pane" / "audit" / "org"
    return [json.loads(p.read_text()) for p in sorted(root.glob("*/result.json"))]


def ou_count() -> int:
    client = boto3.client("organizations", REGION)
    root = client.list_roots()["Roots"][0]["Id"]
    return len(client.list_organizational_units_for_parent(ParentId=root)["OrganizationalUnits"])


def test_plan_status_and_profiles_change_nothing(
    command: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:  # ORG-02, ORG-03, ORG-12
    assert cli.main(["org", "plan", "--profile", "admin", "-f", str(command)]) == 0
    out = capsys.readouterr().out
    assert "Create account aop-verify <ops+aop-verify@example.com>  !hard to undo" in out
    assert cli.main(["--profile", "admin", "org", "status"]) == 0
    assert "Landing zone: none" in capsys.readouterr().out
    arguments = ["org", "profiles", "--profile", "admin", "-f", str(command)]
    assert cli.main([*arguments, "--sso-session", "example"]) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "aop-verify-aop-admin (account aop-verify does not exist yet)" in captured.err
    assert ou_count() == 0
    assert records(tmp_path) == []


def test_apply_records_the_run(
    command: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:  # ORG-05, ORG-10, ORG-12
    arguments = ["--profile", "admin", "-f", str(command)]
    assert cli.main(["org", "apply", *arguments, "--confirm", MANAGEMENT_ID]) == 0
    (record,) = records(tmp_path)
    assert record["status"] == "success"
    assert {step["result"] for step in record["steps"]} == {"success"}
    capsys.readouterr()
    assert cli.main(["org", "plan", *arguments]) == 0
    assert "No changes." in capsys.readouterr().out
    assert cli.main(["org", "profiles", *arguments, "--sso-session", "example"]) == 0
    out = capsys.readouterr().out
    assert "[profile aop-verify-aop-admin]\nsso_session = example\nsso_account_id = " in out


def test_profiles_can_be_appended_safely(
    aws_config: Path, capsys: pytest.CaptureFixture[str]
) -> None:  # ORG-12
    definition = parse_definition(template())
    state = OrgState("o-example", MANAGEMENT_ID, "r-abcd")
    for index, account in enumerate(definition.accounts):
        identifier = str(index) * 12
        state.accounts.append(
            AccountState(identifier, account.name, account.email, "ACTIVE", account.ou)
        )

    def show() -> tuple[str, str]:
        assert org_cli._print_profiles(definition, state, "example") == 0
        captured = capsys.readouterr()
        return captured.out, captured.err

    out, err = show()
    assert [line for line in out.splitlines() if line.startswith("[")] == [
        "[profile aop-verify-aop-admin]",
        "[profile aop-verify-aop-readonly]",
        "[profile audit-aop-readonly]",
        "[profile log-archive-aop-readonly]",
    ]
    assert "\x1b" not in out and "---" not in out
    assert "from here" in err and "to here" in err

    # One already there under another name, one under the same name with other settings.
    aws_config.write_text(
        "[profile mine]\nsso_session = example\nsso_account_id = 222222222222\n"
        "sso_role_name = aop-admin\n"
        "[profile audit-aop-readonly]\nregion = us-east-1\n"
        "[sso-session example]\nsso_region = us-east-1\nsso_start_url = https://example.com\n"
    )
    out, err = show()
    assert "Already configured, not shown: mine" in err
    assert "audit-aop-readonly exists with other settings" in err
    assert out.count("[profile ") == 2

    # Appending the output gives a file that still parses, and nothing is left to add but the
    # conflicting one.
    aws_config.write_text(aws_config.read_text() + out)
    out, err = show()
    assert out == ""
    assert "Nothing to add" in err


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--confirm", "999999999999"], "did not match"),
        (["--read-only", "--confirm", MANAGEMENT_ID], "read-only"),
    ],
)
def test_apply_refuses(
    command: Path, capsys: pytest.CaptureFixture[str], extra: list[str], message: str
) -> None:  # ORG-05
    before = ["--read-only"] if "--read-only" in extra else []
    after = [item for item in extra if item != "--read-only"]
    arguments = [*before, "org", "apply", "--profile", "admin", "-f", str(command), *after]
    assert cli.main(arguments) == 1
    assert message in capsys.readouterr().err
    assert ou_count() == 0


def test_apply_stops_when_the_record_cannot_be_written(
    command: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:  # ORG-10
    blocked = tmp_path / "file"
    blocked.write_text("")
    arguments = ["--audit-dir", str(blocked), "org", "apply", "--profile", "admin"]
    assert cli.main([*arguments, "-f", str(command), "--confirm", MANAGEMENT_ID]) == 1
    assert "cannot write the run record" in capsys.readouterr().err
    assert ou_count() == 0


def test_failure_is_recorded_and_rerun_continues(
    command: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # ORG-07, ORG-10
    arguments = ["org", "apply", "--profile", "admin", "-f", str(command)]
    arguments += ["--confirm", MANAGEMENT_ID]
    original = Executor.run

    def fail_on_tenth(self: Executor, step: Step) -> None:
        if step.action is Action.CREATE_ACCOUNT and step.target == "Audit":
            raise AppError("boom")
        original(self, step)

    monkeypatch.setattr(Executor, "run", fail_on_tenth)
    assert cli.main(arguments) == 1
    assert "boom" in capsys.readouterr().err
    record = records(tmp_path)[0]
    assert record["status"] == "partial"
    results = [step["result"] for step in record["steps"]]
    assert results.count("failed") == 1
    assert results[-1] == "not-run"
    monkeypatch.setattr(Executor, "run", original)
    assert cli.main(arguments) == 0
    statuses = sorted(item["status"] for item in records(tmp_path))
    assert statuses == ["partial", "success"]


def test_wrong_account_is_refused(
    command: Path, capsys: pytest.CaptureFixture[str]
) -> None:  # ORG-06
    command.write_text(template("999999999999"))
    assert cli.main(["org", "plan", "--profile", "admin", "-f", str(command)]) == 1
    assert "999999999999" in capsys.readouterr().err


def test_profile_must_be_explicit(
    command: Path, capsys: pytest.CaptureFixture[str]
) -> None:  # ORG-06
    assert cli.main(["org", "plan", "-f", str(command)]) == 2
    assert "--profile" in capsys.readouterr().err


def test_init_does_not_overwrite(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:  # ORG-13
    arguments = ["org", "init", "--management-account-id", MANAGEMENT_ID]
    arguments += ["--email", "ops@example.com"]
    assert cli.main(arguments) == 0
    path = tmp_path / "xdg-config" / "aws-ops-pane" / "org.yaml"
    assert path.read_text() == template()
    assert path.stat().st_mode & 0o777 == 0o600
    assert cli.main(arguments) == 2
    assert "already exists" in capsys.readouterr().err
