"""ec2.image: own AMIs and those in use (CAT-03)."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from aws_ops_pane.core.graph import LoadState, ResourceGraph
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.registry import registry
from tests.helpers import make_resource
from tests.resources.helpers import cell, load

IMAGE = "ami-12c6146b"  # one of the images moto starts with


def _launch(ec2: Any, image: str) -> str:
    launched = ec2.run_instances(ImageId=image, MinCount=1, MaxCount=1)
    return str(launched["Instances"][0]["InstanceId"])


def test_own_and_used_images_only(ec2: Any) -> None:  # CAT-03
    instance = ResourceKey("ec2.instance", _launch(ec2, IMAGE))
    own = ec2.create_image(InstanceId=instance.id, Name="golden", Description="base")["ImageId"]
    graph = load()
    assert graph.status("ec2.image").state is LoadState.OK
    assert {res.key.id for res in graph.resources("ec2.image")} == {IMAGE, own}

    golden = ResourceKey("ec2.image", own)
    assert cell(graph, golden, "name") == "golden"
    assert cell(graph, golden, "state") == "available"
    assert isinstance(cell(graph, golden, "created_at"), datetime)
    used = ResourceKey("ec2.image", IMAGE)
    assert [ref.key for ref in graph.refs(used)["instances"]] == [instance]


class FakeContext:
    """Serves one instance per image id and records the DescribeImages calls."""

    region = "ap-northeast-1"
    account_id = "123456789012"
    partition = "aws"

    def __init__(self, used: Sequence[str], existing: dict[str, dict[str, Any]]) -> None:
        self._used = used
        self._existing = existing
        self.calls: list[dict[str, Any]] = []

    def client(self, _service: str) -> Any:
        return self

    def get_paginator(self, operation: str) -> Any:
        assert operation == "describe_images"
        return self

    def paginate(self, **params: Any) -> list[dict[str, Any]]:
        self.calls.append(params)
        wanted = params["Filters"][0]["Values"] if "Filters" in params else []
        return [{"Images": [self._existing[i] for i in wanted if i in self._existing]}]

    def loaded(self, type_id: str) -> Sequence[Resource]:
        assert type_id == "ec2.instance"
        return [
            make_resource(type_id, f"i-{index}", {"ImageId": image} if image else {})
            for index, image in enumerate(self._used)
        ]


def test_deregistered_images_are_skipped_and_ids_are_batched() -> None:  # CAT-03, RES-05
    adapter = registry.get("ec2.image")
    assert adapter is not None
    used = ["", *(f"ami-{index:03}" for index in range(250))]
    ctx = FakeContext(used, {"ami-007": {"ImageId": "ami-007", "Name": "old"}})
    assert [res.name for res in adapter.fetch(ctx)] == ["old"]
    own, first, second = ctx.calls
    assert own["Owners"] == ["self"]
    sizes = [len(call["Filters"][0]["Values"]) for call in (first, second)]
    assert sizes == [200, 50]
    assert all("ImageIds" not in call for call in ctx.calls)


def test_no_instances_means_no_second_call() -> None:  # never list every public AMI
    adapter = registry.get("ec2.image")
    assert adapter is not None
    ctx = FakeContext([], {})
    assert list(adapter.fetch(ctx)) == []
    assert len(ctx.calls) == 1


def test_timestamps_and_owner() -> None:
    adapter = registry.get("ec2.image")
    assert adapter is not None
    raw = {"CreationDate": "2026-01-02T03:04:05.000Z", "ImageOwnerAlias": "amazon", "OwnerId": "1"}
    res = make_resource("ec2.image", "ami-1", raw)
    columns = {column.key: column for column in adapter.columns}
    graph = ResourceGraph()
    assert columns["created_at"].evaluate(res, graph) == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert columns["deprecated_at"].evaluate(res, graph) is None
    assert columns["owner"].evaluate(res, graph) == "amazon"


def test_denied(ec2: Any, deny: Any) -> None:  # RES-07
    instance = ResourceKey("ec2.instance", _launch(ec2, IMAGE))
    deny("DescribeImages")
    graph = load()
    assert graph.status("ec2.image").state is LoadState.DENIED
    (ref,) = graph.refs(instance)["image"]
    assert ref.key.id == IMAGE and ref.resolved is False  # the reference is kept (RES-05)
