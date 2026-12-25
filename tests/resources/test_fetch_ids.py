"""Fetching chosen resources and normalizing them, for every type (RES-10, RES-11)."""

import json
import random
from typing import Any

import boto3
import pytest
from botocore.client import BaseClient

from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.fetcher import fetch_current
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.normalize import fingerprint, normalized, normalized_json
from aws_ops_pane.core.registry import registry
from tests.aws_stack import Stack, build_stack
from tests.conftest import TEST_REGION
from tests.resources.helpers import CONTEXT, load

MISSING = {
    "elbv2.load-balancer": "loadbalancer/app/gone/50dc6c495c0c9188",
    "elbv2.listener": "listener/app/gone/50dc6c495c0c9188/f2f7dc8efc522ab2",
    "elbv2.listener-rule": "listener-rule/app/gone/50dc6c495c0c9188/f2f7dc8efc522ab2/9683b2d0",
    "elbv2.target-group": "targetgroup/gone/73e2d6bc24d8a067",
}


@pytest.fixture
def stack(ec2: Any) -> Stack:
    return build_stack(ClientFactory(None, TEST_REGION), TEST_REGION)


def current(*keys: ResourceKey) -> dict[ResourceKey, Resource]:
    return fetch_current(registry, ClientFactory(None, TEST_REGION), CONTEXT, keys)


def missing_key(type_id: str) -> ResourceKey:
    prefix = f"arn:aws:elasticloadbalancing:{TEST_REGION}:123456789012:"
    if type_id in MISSING:
        return ResourceKey(type_id, prefix + MISSING[type_id])
    return ResourceKey(type_id, "gone-0123456789abcdef0")


@pytest.mark.usefixtures("stack")
def test_every_type_can_be_fetched_by_id() -> None:
    graph: ResourceGraph = load()
    for adapter in registry.all():
        listed = graph.resources(adapter.type_id)
        assert listed, adapter.type_id
        chosen = listed[0]
        found = current(chosen.key, missing_key(adapter.type_id))
        assert list(found) == [chosen.key], adapter.type_id
        assert found[chosen.key].name == chosen.name
        assert found[chosen.key].arn == chosen.arn
        if adapter.type_id not in ("iam.role", "acm.certificate"):  # listed without tags
            assert fingerprint(adapter, found[chosen.key]) == fingerprint(adapter, chosen)


@pytest.mark.usefixtures("stack")
def test_reading_calls_no_api_that_returns_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """AUD-12: reads go through Describe*, List* and the few Get* named here."""
    called: set[str] = set()
    original = BaseClient._make_api_call  # type: ignore[attr-defined]

    def record(self: Any, name: str, params: dict[str, Any]) -> Any:
        called.add(name)
        return original(self, name, params)

    monkeypatch.setattr(BaseClient, "_make_api_call", record)
    graph = load()
    current(*(graph.resources(adapter.type_id)[0].key for adapter in registry.all()))
    assert {"DescribeInstances", "GetRole"} <= called
    allowed = {name for name in called if name.startswith(("Describe", "List"))}
    allowed |= {"GetRole", "GetHostedZone"}
    # These can return the user data.
    assert called <= allowed - {"DescribeInstanceAttribute", "DescribeLaunchTemplateVersions"}


def _shuffled(value: Any, path: str, chooser: random.Random, declared: frozenset[str]) -> Any:
    """Reorder every mapping and every list the adapter declares as unordered."""
    if isinstance(value, dict):
        items = list(value.items())
        chooser.shuffle(items)
        return {
            key: _shuffled(item, f"{path}.{key}" if path else key, chooser, declared)
            for key, item in items
        }
    if isinstance(value, list):
        copied = [_shuffled(item, f"{path}[]", chooser, declared) for item in value]
        if path in declared:
            chooser.shuffle(copied)
        return copied
    return value


@pytest.mark.usefixtures("stack")
def test_normalized_json_is_stable_for_every_type() -> None:
    graph = load()
    chooser = random.Random(0)
    for adapter in registry.all():
        declared = frozenset(adapter.set_like_paths)
        for res in graph.resources(adapter.type_id):
            expected = normalized_json(adapter, res)
            assert json.loads(expected)["id"] == res.key.id
            for _ in range(5):
                raw = _shuffled(res.raw, "", chooser, declared)
                again = Resource(res.key, raw, res.name, res.arn, res.tags, res.fetched_at)
                assert normalized_json(adapter, again) == expected, res.key


def test_role_tags_are_part_of_the_current_state(stack: Stack) -> None:
    key = ResourceKey("iam.role", stack.role)
    before = current(key)[key]
    assert before.tags == {"team": "web"}
    adapter = registry.get("iam.role")
    assert adapter is not None
    boto3.client("iam").tag_role(RoleName=stack.role, Tags=[{"Key": "env", "Value": "dev"}])
    after = current(key)[key]
    assert after.tags == {"team": "web", "env": "dev"}
    assert fingerprint(adapter, before) != fingerprint(adapter, after)


def test_target_group_snapshot_has_targets_but_not_their_health(stack: Stack) -> None:  # CAT-05
    key = ResourceKey("elbv2.target-group", stack.target_group)
    adapter = registry.get(key.type_id)
    assert adapter is not None
    res = current(key)[key]
    properties = normalized(adapter, res)["properties"]
    assert [target["Id"] for target in properties["Targets"]] == [stack.instance]
    assert "TargetHealthDescriptions" not in properties

    (target,) = res.raw["TargetHealthDescriptions"]
    before = fingerprint(adapter, res)
    target["TargetHealth"] = {"State": "unhealthy", "Reason": "Target.Timeout"}
    assert fingerprint(adapter, res) == before
    target["TargetHealth"] = {"State": "draining"}
    assert normalized(adapter, res)["properties"]["Targets"] == []
