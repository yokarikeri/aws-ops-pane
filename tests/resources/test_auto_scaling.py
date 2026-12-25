"""Auto Scaling groups and launch templates (CAT-07)."""

import json
from typing import Any

import pytest

from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.fetcher import enrich
from aws_ops_pane.core.graph import LoadState, ResourceGraph
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.normalize import fingerprint, normalized
from aws_ops_pane.core.registry import registry
from aws_ops_pane.resources.autoscaling.tagging import GroupTagsMutator
from aws_ops_pane.resources.tags import TagsSpec
from tests.aws_stack import USER_DATA, build_stack
from tests.conftest import TEST_REGION
from tests.helpers import make_resource
from tests.resources.helpers import CONTEXT, cell, load

GROUP = "autoscaling.group"
TEMPLATE = "ec2.launch-template"


def _targets(graph: ResourceGraph, key: ResourceKey, relation: str) -> list[str]:
    return [ref.key.id for ref in graph.refs(key).get(relation, ())]


def test_group_and_everything_around_it(ec2: Any) -> None:  # CAT-07
    clients = ClientFactory(None, TEST_REGION)
    stack = build_stack(clients, TEST_REGION)
    graph = load()
    group = ResourceKey(GROUP, stack.scaling_group)
    template = ResourceKey(TEMPLATE, stack.launch_template)

    for column, expected in {
        "name": "web",
        "instance_count": 1,
        "desired": 1,
        "min_size": 0,
        "max_size": 2,
        "launch_template": ["web"],
        "target_groups": "asg-tg",
        "subnets": ["app-a", "app-c"],
        "tags": ["team=web"],
    }.items():
        assert cell(graph, group, column) == expected, column
    (instance,) = _targets(graph, group, "instances")
    assert _targets(graph, ResourceKey("ec2.instance", instance), "auto_scaling_groups") == ["web"]
    assert _targets(graph, group, "launch_templates") == [template.id]
    assert _targets(graph, template, "auto_scaling_groups") == ["web"]

    adapter, res = registry.get(GROUP), graph.get(group)
    assert adapter is not None and res is not None
    (table,) = adapter.detail_tables(res, graph)
    assert instance in table.rows[0][0]
    assert table.rows[0][2:4] == ("InService", "Healthy")

    # What the group does by itself is no change, but a tag that starts to propagate is.
    before = fingerprint(adapter, res)
    assert normalized(adapter, res)["properties"]["PropagatedTagKeys"] == ["team"]
    res.raw["Instances"] = []
    assert fingerprint(adapter, res) == before
    res.raw["Tags"][0]["PropagateAtLaunch"] = False
    assert fingerprint(adapter, res) != before


def test_launch_templates_of_a_mixed_instances_policy() -> None:  # CAT-07
    policy = {
        "LaunchTemplate": {
            "LaunchTemplateSpecification": {"LaunchTemplateId": "lt-1"},
            "Overrides": [
                {"InstanceType": "t3.micro"},
                {"LaunchTemplateSpecification": {"LaunchTemplateId": "lt-2"}},
            ],
        }
    }
    mixed = make_resource(GROUP, "mixed", {"MixedInstancesPolicy": policy})
    old = make_resource(GROUP, "old", {"LaunchConfigurationName": "legacy"})
    graph = ResourceGraph()
    graph.add(GROUP, [mixed, old])
    graph.link(registry.relations_for)
    assert _targets(graph, mixed.key, "launch_templates") == ["lt-1", "lt-2"]
    assert cell(graph, old.key, "launch_template") == "legacy"


def test_tags_keep_whether_they_propagate() -> None:  # CAT-05
    tags = [
        {"Key": "team", "Value": "web", "PropagateAtLaunch": True},
        {"Key": "cost", "Value": "1", "PropagateAtLaunch": False},
    ]
    res = make_resource(GROUP, "web", {"Tags": tags})
    mutator = GroupTagsMutator()
    old = TagsSpec(tags={"team": "web", "cost": "1"})
    plan = mutator.plan("update", res, old, TagsSpec(tags={"team": "api", "new": "x"}))
    put, delete = plan.operations
    assert (put.api, delete.api) == ("CreateOrUpdateTags", "DeleteTags")
    assert {tag["Key"]: tag["PropagateAtLaunch"] for tag in put.params["Tags"]} == {
        "team": True,
        "new": False,
    }
    assert [tag["Key"] for tag in delete.params["Tags"]] == ["cost"]
    assert mutator.notes(res)["tags"][-1] == "  team"


def _template_details(clients: ClientFactory, key: ResourceKey) -> tuple[ResourceGraph, Resource]:
    graph = load()
    adapter, res = registry.get(TEMPLATE), graph.get(key)
    assert adapter is not None and res is not None
    assert adapter.detail_tables(res, graph) == ()
    res.extra = enrich(adapter, clients, CONTEXT, res)
    return graph, res


def test_template_versions_without_user_data(ec2: Any) -> None:  # CAT-07, AUD-12
    clients = ClientFactory(None, TEST_REGION)
    stack = build_stack(clients, TEST_REGION)
    key = ResourceKey(TEMPLATE, stack.launch_template)
    graph, res = _template_details(clients, key)
    adapter = registry.get(TEMPLATE)
    assert adapter is not None
    (table,) = adapter.detail_tables(res, graph)
    ((version, image, kind, _key, groups, _profile, user_data, _text),) = table.rows
    assert (version, kind, groups, user_data) == ("1", "t3.micro", "web", "yes")
    assert image.startswith("ami-")
    assert USER_DATA not in json.dumps([res.raw, res.extra], default=str)

    ec2.create_launch_template_version(
        LaunchTemplateId=key.id, LaunchTemplateData={"InstanceType": "t3.small"}
    )
    graph, res = _template_details(clients, key)
    (table,) = adapter.detail_tables(res, graph)
    assert [(row[0], row[2], row[6]) for row in table.rows] == [
        ("1", "t3.micro", "yes"),
        ("2", "t3.small", "no"),
    ]


@pytest.mark.parametrize(
    ("type_id", "action"),
    [
        (GROUP, "autoscaling:DescribeAutoScalingGroups"),
        (TEMPLATE, "ec2:DescribeLaunchTemplates"),
    ],
)
@pytest.mark.usefixtures("ec2")
def test_empty_and_denied(deny: Any, type_id: str, action: str) -> None:  # RES-07
    graph = load()
    assert graph.resources(type_id) == ()
    assert graph.status(type_id).state is LoadState.OK
    deny(action.partition(":")[2])
    graph = load()
    assert graph.status(type_id).message == f"Access denied: {action}"
