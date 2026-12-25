"""Using a recorded document again, with and without the UI (MUT-16, MUT-17, AUD-14)."""

import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

from aws_ops_pane import cli
from aws_ops_pane.audit.store import AuditStore
from aws_ops_pane.aws.context import connect, find_profile
from aws_ops_pane.aws.fetcher import load_graph
from aws_ops_pane.config.settings import Settings
from aws_ops_pane.core.errors import AppError
from aws_ops_pane.core.model import ResourceKey
from aws_ops_pane.core.registry import registry
from aws_ops_pane.mutation.document import (
    Target,
    check_document,
    read_request,
    render_request,
    render_template,
)
from aws_ops_pane.mutation.gates import Proposal
from aws_ops_pane.mutation.service import ChangeService
from aws_ops_pane.resources.ec2.rules import SecurityGroupSpec
from tests.audit.helpers import git
from tests.conftest import TEST_REGION

ACCOUNT = "123456789012"
NEW_GROUP = f"""\
apiVersion: aws-ops-pane/v1
kind: ec2.security-group
action: create
target:
  account_id: "{ACCOUNT}"
  region: {TEST_REGION}
spec:
  group_name: web
  description: Web servers
  vpc_id: VPC
  ingress:
    - protocol: tcp
      ports: 443
      source: 10.0.0.0/8
  egress:
    - protocol: all
      ports: all
      destination: 0.0.0.0/0
  tags:
    team: web
"""


def group_spec(group: str, tags: dict[str, str]) -> SecurityGroupSpec:
    data = {"group_name": group, "description": "d", "vpc_id": "vpc-1", "ingress": []}
    return SecurityGroupSpec.model_validate({**data, "egress": [], "tags": tags})


def test_request_is_laid_over_the_present_state() -> None:  # MUT-16
    target = Target("sg-2", ACCOUNT, TEST_REGION, "sha256:now")
    template = render_template(
        "ec2.security-group", "update", target, group_spec("db", {"team": "db"})
    )
    request = read_request(
        NEW_GROUP.replace("create", "update")
        .replace("  account_id", "  id: sg-1\n  fingerprint: sha256:then\n  account_id")
        .replace(
            "  egress:\n    - protocol: all\n      ports: all\n      destination: 0.0.0.0/0\n", ""
        )
    )
    text = render_request(template, request)
    spec, problems = check_document(text, template)
    assert not problems and isinstance(spec, SecurityGroupSpec)
    assert (spec.group_name, spec.vpc_id) == ("db", "vpc-1")  # read-only: as they are now
    assert spec.tags == {"team": "web"} and len(spec.ingress) == 1
    assert spec.egress == ()  # not mentioned: as it is now

    odd = read_request(
        NEW_GROUP.replace("create", "update").replace("  region", "  id: a\n  region")
    )
    assert odd.target_id == "a"
    text = render_request(template, read_request(NEW_GROUP.replace("tags:", "tagz:")))
    assert any("tagz" in problem.text() for problem in check_document(text, template)[1])


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("aws-ops-pane/v1", "v2", "apiVersion"),
        ("kind: ec2.security-group", "kind:", "kind"),
        ("action: create", "action: update", "target.id"),
        (f"  region: {TEST_REGION}\n", "", "target.region"),
        ("spec:", "spec: [", "YAML"),
    ],
)
def test_unusable_files(old: str, new: str, message: str) -> None:
    with pytest.raises(AppError, match=message):
        read_request(NEW_GROUP.replace(old, new))


# --------------------------------------------------------------------------- plan and apply


class Shell:
    """Runs the real command line against moto."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
        self.ec2 = boto3.client("ec2", region_name=TEST_REGION)
        self.vpc = self.ec2.create_vpc(CidrBlock="10.0.0.0/16")["Vpc"]["VpcId"]
        self.audit = tmp_path / "audit"
        self.file = tmp_path / "request.yaml"
        self.config = tmp_path / "config.toml"
        self.config.write_text("")
        self.answers: list[str] = []
        self.asked: list[str] = []
        self._capsys = capsys
        monkeypatch.setattr("builtins.input", self._input)

    def _input(self, prompt: str) -> str:
        self.asked.append(prompt)
        if not self.answers:
            raise EOFError
        return self.answers.pop(0)

    def run(self, command: str, text: str, *options: str, answer: str = "") -> tuple[int, str]:
        self.file.write_text(text.replace("VPC", self.vpc))
        self.answers = [answer] if answer else []
        audit = ("--audit-dir", str(self.audit), "--config", str(self.config), "--lang", "en")
        code = cli.main([*audit, command, "-f", str(self.file), "--profile", "dev", *options])
        captured = self._capsys.readouterr()
        return code, captured.out + captured.err

    def groups(self) -> list[Any]:
        found = self.ec2.describe_security_groups(
            Filters=[{"Name": "group-name", "Values": ["web"]}]
        )
        return list(found["SecurityGroups"])

    @property
    def store(self) -> AuditStore:
        return AuditStore(self.audit, registry)


@pytest.fixture
def shell(
    tmp_path: Path,
    aws_config: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Iterator[Shell]:
    aws_config.write_text(
        "[profile dev]\naws_access_key_id = testing\naws_secret_access_key = testing\n"
    )
    handlers = logging.getLogger().handlers[:]
    with mock_aws():
        yield Shell(tmp_path, monkeypatch, capsys)
    for handler in logging.getLogger().handlers:
        if handler not in handlers:
            handler.close()
    logging.getLogger().handlers = handlers


def changed_signs(diff: str) -> set[str]:
    """Which of + and - there are below the two lines with the file names."""
    return {line[0] for line in diff.splitlines()[2:]} & {"+", "-"}


def test_create_update_repeat_delete(shell: Shell) -> None:  # MUT-17, AUD-14
    code, out = shell.run("plan", NEW_GROUP)
    assert code == 0, out
    assert "ec2:CreateSecurityGroup  [dry-run-ok]" in out and "[skipped]" in out
    assert not shell.groups() and not shell.audit.exists()

    code, out = shell.run("apply", NEW_GROUP, answer="n")
    assert code == 1 and "Not confirmed" in out and not shell.groups()
    code, out = shell.run("apply", NEW_GROUP)  # no terminal to ask
    assert code == 1 and not shell.groups()
    code, out = shell.run("apply", NEW_GROUP, answer="y")
    assert code == 0 and "Recorded as" in out
    (group,) = shell.groups()

    (created,) = shell.store.history(10).records
    assert created.target == group["GroupId"]
    assert changed_signs(shell.store.diff(created)) == {"+"}

    target = f"  id: {group['GroupId']}\n  account_id"
    update = (
        NEW_GROUP.replace("create", "update")
        .replace("  account_id", target)
        .replace("ports: 443", "ports: 8443")
    )
    code, out = shell.run("apply", update, "--yes")
    assert code == 0 and not shell.asked[3:]
    recorded = shell.store.read_request(shell.store.history(10).records[0])
    assert "ports: 8443" in recorded and "fingerprint: sha256:" in recorded
    code, out = shell.run("apply", recorded, "--yes")  # the state is another one by now
    assert code == 0 and "No change" in out and shell.store.history(10).total == 2

    delete = update.replace("action: update", "action: delete")
    code, out = shell.run("apply", delete, answer="y")
    assert code == 1 and shell.groups()  # MUT-10: the id is needed
    code, out = shell.run("apply", delete, answer=group["GroupId"])
    assert code == 0 and not shell.groups()
    history = shell.store.history(2)
    assert [record.action for record in history.records] == ["delete", "update"]
    assert history.total == 3
    assert changed_signs(shell.store.diff(history.records[0])) == {"-"}
    subjects = git(shell.audit, "log", "--format=%s").splitlines()
    assert len(subjects) == 6


def test_reuse_on_another_group_brings_only_the_difference(
    shell: Shell, tmp_path: Path
) -> None:  # MUT-16
    assert shell.run("apply", NEW_GROUP, "--yes")[0] == 0
    (first,) = shell.groups()
    rule = "    - protocol: tcp\n      ports: 443\n      source: 10.0.0.0/8\n"
    update = NEW_GROUP.replace("create", "update").replace(
        "  account_id", f"  id: {first['GroupId']}\n  account_id"
    )
    update = update.replace(rule, rule + rule.replace("443", "8443"))
    assert shell.run("apply", update, "--yes")[0] == 0

    other = shell.ec2.create_security_group(GroupName="alb", Description="d", VpcId=shell.vpc)
    https: Any = {
        "IpProtocol": "tcp",
        "FromPort": 443,
        "ToPort": 443,
        "IpRanges": [{"CidrIp": "10.0.0.0/8", "Description": "from the VPC"}],
    }
    shell.ec2.authorize_security_group_ingress(GroupId=other["GroupId"], IpPermissions=[https])
    shell.ec2.create_tags(Resources=[other["GroupId"]], Tags=[{"Key": "Name", "Value": "alb"}])

    settings = Settings()
    clients, context = connect(find_profile("dev"), TEST_REGION, settings)
    changes = ChangeService(
        registry,
        clients,
        context,
        settings,
        audit_dir=shell.audit,
        drafts_dir=tmp_path / "drafts",
        environ={},
    )
    graph = load_graph(registry, clients, context, max_workers=4)
    record = changes.history().records[0]
    request = changes.recorded_request(record, graph)

    def proposal(group: str) -> Proposal:
        key = ResourceKey("ec2.security-group", group)
        template, text = changes.start_request(request, key, graph)
        spec, problems = check_document(text, template)
        assert spec is not None and not problems
        return changes.prepare(template, spec, text, graph)

    assert not proposal(first["GroupId"]).operations
    (check,) = proposal(other["GroupId"]).operations
    assert check.operation.api == "AuthorizeSecurityGroupIngress"
    assert [item["FromPort"] for item in check.operation.params["IpPermissions"]] == [8443]


def test_refusals(shell: Shell) -> None:  # MUT-10, MUT-13, MUT-17
    code, out = shell.run("apply", NEW_GROUP.replace(ACCOUNT, "210987654321"), "--yes")
    assert code == 1 and "account 210987654321" in out
    code, out = shell.run("plan", NEW_GROUP, "--region", "us-east-1")
    assert code == 2 and "us-east-1" in out
    code, out = shell.run("plan", NEW_GROUP.replace("ports: 443", "ports: x"))
    assert code == 1 and "spec.ingress.0" in out
    code, out = shell.run("plan", "nonsense")
    assert code == 2
    shell.config.write_text('[[profile_rules]]\nmatch = "dev"\nprotected = true\n')
    code, out = shell.run("apply", NEW_GROUP, "--yes")
    assert code == 1 and "protected" in out
    shell.config.write_text('[[profile_rules]]\nmatch = "dev"\nread_only = true\n')
    code, out = shell.run("apply", NEW_GROUP, answer="y")
    assert code == 1 and "ead-only" in out
    assert not shell.groups() and not shell.audit.exists()


def test_damaged_record_does_not_hide_the_others(shell: Shell) -> None:  # AUD-14
    assert shell.run("apply", NEW_GROUP, "--yes")[0] == 0
    bad = shell.audit / "changes/2020/01/20200101T000000Z-0000/change.yaml"
    bad.parent.mkdir(parents=True)
    bad.write_text("nope")
    history = shell.store.history(10)
    assert (len(history.records), history.total, history.unreadable) == (1, 2, 1)
