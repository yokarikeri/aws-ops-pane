"""Gate 2 and execution, with moto and with stubbed answers (MUT-06 to MUT-12, CAT-05)."""

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from botocore.stub import Stubber
from moto import mock_aws

from aws_ops_pane import resources  # noqa: F401  (registers the adapters)
from aws_ops_pane.audit.record import ChangeStatus, OperationResult
from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.context import AwsContext
from aws_ops_pane.config.settings import AuditSettings, Settings
from aws_ops_pane.core.errors import AppError, AuditError, AuthExpiredError
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.registry import registry
from aws_ops_pane.mutation.document import check_document
from aws_ops_pane.mutation.gates import InvalidChangeError, Precheck, Proposal, StaleError
from aws_ops_pane.mutation.service import ChangeService
from aws_ops_pane.resources.ec2.tagging import Ec2TagsMutator
from aws_ops_pane.resources.tags import MAX_TAGS, TagsSpec
from tests.audit.helpers import git
from tests.conftest import TEST_REGION
from tests.helpers import make_resource

CONTEXT = AwsContext(
    profile="dev",
    region=TEST_REGION,
    account_id="123456789012",
    caller_arn="arn:aws:sts::123456789012:assumed-role/Admin/alice",
)
GRAPH = ResourceGraph()


def no_progress(index: int, total: int, operation: Any) -> None:
    pass


@pytest.fixture
def clients() -> Iterator[ClientFactory]:
    with mock_aws():
        yield ClientFactory(None, TEST_REGION)


@pytest.fixture
def vpc(clients: ClientFactory) -> ResourceKey:
    ec2 = clients.client("ec2")
    vpc_id = ec2.create_vpc(CidrBlock="10.0.0.0/16")["Vpc"]["VpcId"]
    tags = [{"Key": "Name", "Value": "main"}, {"Key": "Old", "Value": "1"}]
    ec2.create_tags(Resources=[vpc_id], Tags=tags)
    return ResourceKey("ec2.vpc", vpc_id)


type Make = Callable[..., ChangeService]


@pytest.fixture
def make(clients: ClientFactory, tmp_path: Path) -> Make:
    def build(settings: Settings | None = None, context: AwsContext = CONTEXT) -> ChangeService:
        return ChangeService(
            registry,
            clients,
            context,
            settings or Settings(),
            audit_dir=tmp_path / "audit",
            drafts_dir=tmp_path / "drafts",
            environ={},
        )

    return build


def propose(service: ChangeService, key: ResourceKey, *edits: tuple[str, str]) -> Proposal:
    template = service.start(key, "update", GRAPH)
    text = template.text
    for old, new in edits:
        assert old in text
        text = text.replace(old, new)
    spec, problems = check_document(text, template)
    assert spec is not None, problems
    return service.prepare(template, spec, text, GRAPH)


def tags_of(clients: ClientFactory, key: ResourceKey) -> dict[str, str]:
    (vpc,) = clients.client("ec2").describe_vpcs(VpcIds=[key.id])["Vpcs"]
    return {tag["Key"]: tag["Value"] for tag in vpc.get("Tags", [])}


EDITS = (("Name: main", "Name: prod\n    Port: 443"), ("    Old: 1\n", ""))


def test_tags_from_template_to_record(
    make: Make, clients: ClientFactory, vpc: ResourceKey, tmp_path: Path
) -> None:  # MUT-07, MUT-08, MUT-11, MUT-12
    service = make()
    proposal = propose(service, vpc, *EDITS)
    assert [item.operation.api for item in proposal.operations] == ["CreateTags", "DeleteTags"]
    assert {item.precheck for item in proposal.operations} == {Precheck.DRY_RUN_OK}
    assert not proposal.blocked and proposal.confirmation == vpc.id
    changed = [line for line in proposal.diff.splitlines()[2:] if line[0] in "+-"]
    assert changed == ["-  Name: main", "-  Old: 1", "+  Name: prod", "+  Port: 443"]
    assert tags_of(clients, vpc) == {"Name": "main", "Old": "1"}  # DryRun changed nothing

    seen: list[int] = []
    outcome = service.apply(proposal, GRAPH, lambda index, _total, _op: seen.append(index))
    assert outcome.status is ChangeStatus.SUCCESS and not outcome.warnings and seen == [1, 2]
    assert tags_of(clients, vpc) == {"Name": "prod", "Port": "443"}
    assert outcome.after is not None and outcome.after[vpc].name == "prod"
    assert all(operation.request_id for operation in outcome.record.operations)
    assert git(tmp_path / "audit", "rev-list", "--count", "HEAD") == "2"
    request = next((tmp_path / "audit").glob("changes/*/*/*/request.yaml")).read_text()
    assert request == proposal.request


def test_nothing_changed(make: Make, vpc: ResourceKey) -> None:  # MUT-07
    proposal = propose(make(), vpc)
    assert proposal.operations == () and proposal.diff == ""


def test_change_by_someone_else_stops(
    make: Make, clients: ClientFactory, vpc: ResourceKey, tmp_path: Path
) -> None:  # MUT-06
    service = make()
    template = service.start(vpc, "update", GRAPH)
    proposal = propose(service, vpc, *EDITS)
    clients.client("ec2").create_tags(Resources=[vpc.id], Tags=[{"Key": "X", "Value": "1"}])
    with pytest.raises(StaleError):
        service.prepare(template, template.spec, template.text, GRAPH)
    with pytest.raises(StaleError):  # it was still unchanged when the preview was made
        service.apply(proposal, GRAPH, no_progress)
    assert not (tmp_path / "audit").exists()
    clients.client("ec2").delete_vpc(VpcId=vpc.id)
    with pytest.raises(StaleError):
        service.prepare(template, template.spec, template.text, GRAPH)
    with pytest.raises(AppError):
        service.start(vpc, "update", GRAPH)


def test_no_change_without_a_record(
    make: Make, clients: ClientFactory, vpc: ResourceKey, tmp_path: Path
) -> None:  # MUT-12
    service = make()
    proposal = propose(service, vpc, *EDITS)
    (tmp_path / "audit").write_text("a file, not a directory")
    with pytest.raises(AuditError):
        service.apply(proposal, GRAPH, no_progress)
    assert tags_of(clients, vpc) == {"Name": "main", "Old": "1"}


def test_partial_failure_stops_and_is_recorded(
    make: Make,
    clients: ClientFactory,
    vpc: ResourceKey,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # MUT-11
    service = make()
    proposal = propose(service, vpc, *EDITS)
    ec2 = clients.client("ec2")

    def refuse(**_params: Any) -> None:
        raise ec2.exceptions.ClientError(
            {
                "Error": {"Code": "RequestLimitExceeded", "Message": "slow down"},
                "ResponseMetadata": {"RequestId": "r-1"},
            },
            "DeleteTags",
        )

    monkeypatch.setattr(ec2, "delete_tags", refuse)
    outcome = service.apply(proposal, GRAPH, no_progress)
    first, second = outcome.record.operations
    assert outcome.status is ChangeStatus.PARTIAL
    assert first.result is OperationResult.SUCCESS
    assert (second.result, second.request_id) == (OperationResult.FAILED, "r-1")
    assert "slow down" in (second.error or "")
    assert outcome.after is not None
    assert outcome.after[vpc].tags == {"Name": "prod", "Old": "1", "Port": "443"}
    assert git(tmp_path / "audit", "log", "-1", "--format=%s").endswith("[partial]")


def new_group(service: ChangeService, vpc: ResourceKey, graph: ResourceGraph) -> Proposal:
    template = service.start_create("ec2.security-group", None, graph)
    rule = {"protocol": "tcp", "ports": "443", "source": "10.0.0.0/8"}
    filled = {"group_name": "web", "description": "Web", "vpc_id": vpc.id, "ingress": [rule]}
    spec = type(template.spec).model_validate({**template.spec.model_dump(), **filled})
    return service.prepare(template, spec, template.text, graph)


def test_later_calls_get_the_new_id(
    make: Make, clients: ClientFactory, vpc: ResourceKey, monkeypatch: pytest.MonkeyPatch
) -> None:  # MUT-02
    service = make()
    proposal = new_group(service, vpc, GRAPH)
    assert [item.precheck for item in proposal.operations] == [
        Precheck.DRY_RUN_OK,
        Precheck.SKIPPED,
    ]
    assert proposal.confirmation == "web" and proposal.scope == ()
    ec2 = clients.client("ec2")
    authorize, calls = ec2.authorize_security_group_ingress, []

    def not_known_yet(**params: Any) -> Any:
        calls.append(params["GroupId"])
        if len(calls) == 1:
            error = {"Error": {"Code": "InvalidGroup.NotFound", "Message": "wait"}}
            raise ec2.exceptions.ClientError(error, "AuthorizeSecurityGroupIngress")
        return authorize(**params)

    monkeypatch.setattr(ec2, "authorize_security_group_ingress", not_known_yet)
    monkeypatch.setattr("aws_ops_pane.mutation.executor._SETTLE_SECONDS", 0)
    outcome = service.apply(proposal, GRAPH, no_progress)
    record = outcome.record
    assert outcome.status is ChangeStatus.SUCCESS and calls == [record.target] * 2
    assert record.scope == [f"ec2.security-group/{record.target}"]
    assert record.operations[1].params["GroupId"] == record.target
    assert outcome.after is not None and len(outcome.after) == 1


def test_failed_creation_is_recorded(
    make: Make, clients: ClientFactory, vpc: ResourceKey, tmp_path: Path
) -> None:  # MUT-02, AUD-06
    service = make()
    proposal = new_group(service, vpc, GRAPH)
    clients.client("ec2").create_security_group(GroupName="web", Description="x", VpcId=vpc.id)
    outcome = service.apply(proposal, GRAPH, no_progress)
    assert outcome.status is ChangeStatus.FAILED and outcome.record.scope == []
    subject = git(tmp_path / "audit", "log", "-1", "--format=%s")
    assert subject == "apply(ec2.security-group): create (web) [failed]"


def test_recording_can_be_switched_off(
    make: Make, clients: ClientFactory, vpc: ResourceKey, tmp_path: Path
) -> None:  # AUD-13
    service = make(Settings(audit=AuditSettings(enabled=False)))
    outcome = service.apply(propose(service, vpc, *EDITS), GRAPH, no_progress)
    assert outcome.status is ChangeStatus.SUCCESS
    assert tags_of(clients, vpc)["Name"] == "prod" and not (tmp_path / "audit").exists()


def test_read_only_context(make: Make, vpc: ResourceKey) -> None:  # MUT-13
    context = AwsContext("dev", TEST_REGION, "123456789012", "arn:x", read_only=True)
    with pytest.raises(AppError, match="Read-only"):
        make(context=context).start(vpc, "update", GRAPH)


# --------------------------------------------------------------------------- DryRun answers


def dry_run(clients: ClientFactory, vpc: ResourceKey, make: Make, code: str) -> Proposal:
    service = make()
    template = service.start(vpc, "update", GRAPH)
    text = template.text.replace("Name: main", "Name: prod")
    spec, _ = check_document(text, template)
    assert spec is not None
    current = clients.client("ec2").describe_vpcs(VpcIds=[vpc.id])
    with Stubber(clients.client("ec2")) as stub:
        stub.add_response("describe_vpcs", current)
        message = "You are not authorized. Encoded authorization failure message: abcDEF_123"
        stub.add_client_error("create_tags", code, message, expected_params=None)
        return service.prepare(template, spec, text, GRAPH)


def test_dry_run_denied_blocks(make: Make, clients: ClientFactory, vpc: ResourceKey) -> None:
    proposal = dry_run(clients, vpc, make, "UnauthorizedOperation")  # MUT-08
    assert proposal.blocked
    assert proposal.operations[0].detail == "You are not authorized."
    with pytest.raises(ValueError, match="cannot be applied"):
        make().apply(proposal, GRAPH, no_progress)


def test_dry_run_with_expired_session(make: Make, clients: ClientFactory, vpc: ResourceKey) -> None:
    with pytest.raises(AuthExpiredError):
        dry_run(clients, vpc, make, "ExpiredToken")


# --------------------------------------------------------------------------- tags


def _vpc_with(tags: dict[str, str]) -> Resource:
    res = make_resource("ec2.vpc", "vpc-1")
    res.tags = tags
    return res


def test_managed_tags_are_shown_but_not_edited() -> None:  # CAT-05
    mutator = Ec2TagsMutator()
    res = _vpc_with({"aws:cloudformation:stack-name": "net", "Name": "x"})
    assert mutator.to_spec(res, GRAPH).tags == {"Name": "x"}
    assert any("stack-name: net" in line for line in mutator.notes(res)["tags"])
    with pytest.raises(ValueError, match="managed by AWS"):
        TagsSpec(tags={"aws:x": "1"})


def test_tag_limits() -> None:
    TagsSpec(tags={"k" * 128: "v" * 256})
    for tags in ({"": "x"}, {"k" * 129: ""}, {"k": "v" * 257}, {str(i): "" for i in range(51)}):
        with pytest.raises(ValueError):
            TagsSpec(tags=tags)


def test_full_tags_make_room_first() -> None:
    old = {f"k{i:02}": "" for i in range(MAX_TAGS)}
    new = {**old, "new": ""}
    del new["k00"]
    mutator = Ec2TagsMutator()
    plan = mutator.plan("update", _vpc_with(old), TagsSpec(tags=old), TagsSpec(tags=new))
    assert [operation.api for operation in plan.operations] == ["DeleteTags", "CreateTags"]


def test_invalid_change_error_lists_the_problems() -> None:
    from aws_ops_pane.mutation.document import Problem

    assert str(InvalidChangeError([Problem("no", ("spec", "a"), 3)])) == "line 3: spec.a: no"
