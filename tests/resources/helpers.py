"""Shared by the adapter tests: load the graph from moto and look at it."""

from typing import Any

from aws_ops_pane import resources  # noqa: F401  (registers the adapters)
from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.context import AwsContext
from aws_ops_pane.aws.fetcher import load_graph
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import ResourceKey
from aws_ops_pane.core.registry import registry
from tests.conftest import TEST_REGION

CONTEXT = AwsContext("test", TEST_REGION, "123456789012", "arn:aws:iam::123456789012:user/test")


def load() -> ResourceGraph:
    return load_graph(registry, ClientFactory(None, TEST_REGION), CONTEXT)


def cell(graph: ResourceGraph, key: ResourceKey, column: str) -> object:
    adapter = registry.get(key.type_id)
    res = graph.get(key)
    assert adapter is not None and res is not None
    definition = next(col for col in adapter.columns if col.key == column)
    return definition.evaluate(res, graph)


def name_tag(name: str, resource_type: str) -> list[dict[str, Any]]:
    return [{"ResourceType": resource_type, "Tags": [{"Key": "Name", "Value": name}]}]
