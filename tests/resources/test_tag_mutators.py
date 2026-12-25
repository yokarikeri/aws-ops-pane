"""Editing the tags of every type that has them, end to end with moto (CAT-05)."""

from pathlib import Path
from typing import Any

from aws_ops_pane.audit.record import ChangeStatus
from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.config.settings import Settings
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.registry import registry
from aws_ops_pane.mutation.gates import Precheck
from aws_ops_pane.mutation.service import ChangeService
from aws_ops_pane.resources.iam.tagging import RoleTagsMutator
from aws_ops_pane.resources.tags import TagsMutator, TagsSpec
from tests.aws_stack import build_stack
from tests.conftest import TEST_REGION
from tests.helpers import make_resource
from tests.resources.helpers import CONTEXT, load

GRAPH = ResourceGraph()


def test_every_type_but_the_instance_profile(ec2: Any, tmp_path: Path) -> None:
    clients = ClientFactory(None, TEST_REGION)
    build_stack(clients, TEST_REGION)
    service = ChangeService(
        registry,
        clients,
        CONTEXT,
        Settings(),
        audit_dir=tmp_path / "audit",
        drafts_dir=tmp_path,
        environ={},
    )
    graph = load()
    without = {a.type_id for a in registry.all() if not isinstance(a.mutator, TagsMutator)}
    assert without == {"iam.instance-profile"}
    for adapter in registry.all():
        if adapter.type_id in without:
            continue
        key = graph.resources(adapter.type_id)[0].key
        for tags in ({"a": "1", "b": "2"}, {"a": "3"}):
            template = service.start(key, "update", graph)
            desired = template.spec.model_copy(update={"tags": tags})
            proposal = service.prepare(template, desired, template.text, graph)
            known = {item.precheck for item in proposal.operations}
            assert known <= {Precheck.DRY_RUN_OK, Precheck.PARAMS_OK, Precheck.POLICY_OK}, key
            outcome = service.apply(proposal, graph, lambda *_args: None)
            assert outcome.status is ChangeStatus.SUCCESS, outcome.record
            assert outcome.after is not None
            if adapter.type_id == "ec2.launch-template":  # moto describes it with its first tags
                found = ec2.describe_tags(Filters=[{"Name": "resource-id", "Values": [key.id]}])
                assert {tag["Key"]: tag["Value"] for tag in found["Tags"]} == {**tags, "b": "2"}
                continue
            assert outcome.after[key].tags == tags, key


def test_iam_keys_differing_in_case_only() -> None:
    mutator = RoleTagsMutator()
    old, new = TagsSpec(tags={"Name": "x"}), TagsSpec(tags={"name": "x"})
    plan = mutator.plan("update", make_resource("iam.role", "r"), old, new)
    assert [operation.api for operation in plan.operations] == ["UntagRole", "TagRole"]
    (issue,) = mutator.validate(old, TagsSpec(tags={"Name": "x", "name": "y"}), GRAPH)
    assert issue.severity == "error" and issue.path == ("tags", "name")
