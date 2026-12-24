"""Registering and deregistering targets (CAT-05, §4.1)."""

from typing import Any

import pytest
from pydantic import ValidationError

from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.mutator import Issue, Operation
from aws_ops_pane.resources.elbv2.targets import TargetGroupMutator, TargetGroupSpec
from tests.helpers import make_resource

MUTATOR = TargetGroupMutator()
GRAPH = ResourceGraph()
ARN = "arn:aws:elasticloadbalancing:ap-northeast-1:123456789012:targetgroup/web/73e2d6bc24d8a067"


def health(state: str, target_id: str, port: int = 80, zone: str | None = None) -> dict[str, Any]:
    target: dict[str, Any] = {"Id": target_id, "Port": port}
    if zone:
        target["AvailabilityZone"] = zone
    return {"Target": target, "TargetHealth": {"State": state}}


def group(*targets: dict[str, Any], target_type: str = "instance") -> Resource:
    raw = {"TargetType": target_type, "Port": 80, "TargetHealthDescriptions": list(targets)}
    return make_resource("elbv2.target-group", ARN, raw, name="web")


def change(res: Resource, *targets: dict[str, Any]) -> tuple[tuple[Operation, ...], list[Issue]]:
    old = MUTATOR.to_spec(res, GRAPH)
    new = TargetGroupSpec.model_validate({**old.model_dump(), "targets": list(targets)})
    new = MUTATOR.resolve(res, new, GRAPH)
    plan = MUTATOR.plan("update", res, old, new)
    return plan.operations, list(MUTATOR.validate(old, new, GRAPH))


def test_registers_before_it_deregisters() -> None:
    res = group(health("healthy", "i-1"), health("draining", "i-9"))
    (register, deregister), issues = change(res, {"id": "i-2"}, {"id": "i-9", "port": "80"})
    assert not issues and register.api == "RegisterTargets"
    assert register.params["Targets"] == [{"Id": "i-2", "Port": 80}, {"Id": "i-9", "Port": 80}]
    assert deregister.api == "DeregisterTargets"
    assert deregister.params == {"TargetGroupArn": ARN, "Targets": [{"Id": "i-1", "Port": 80}]}
    assert change(res, {"id": "i-1"}) == ((), [])


def test_zone_of_an_address() -> None:
    res = group(health("healthy", "10.0.0.5", zone="ap-northeast-1a"), target_type="ip")
    assert change(res, {"id": "10.0.0.5"}) == ((), [])  # AWS fills the zone in by itself
    _, (issue,) = change(res, {"id": "10.0.0.5", "availability_zone": "all"})
    assert issue.severity == "error"

    old = MUTATOR.to_spec(res, GRAPH)
    wanted = TargetGroupSpec.model_validate(
        {**old.model_dump(), "targets": [{"id": "10.0.0.5", "port": "80"}]}
    )
    assert wanted != old and MUTATOR.reached(wanted, old)
    assert not MUTATOR.reached(wanted.model_copy(update={"targets": ()}), old)


@pytest.mark.parametrize(
    ("target_type", "target_id"), [("instance", "10.0.0.1"), ("ip", "i-1"), ("alb", "web")]
)
def test_target_type(target_type: str, target_id: str) -> None:
    _, (issue,) = change(group(target_type=target_type), {"id": target_id})
    assert issue.severity == "error" and target_type in issue.message


def test_mistakes() -> None:
    with pytest.raises(ValidationError, match="twice"):
        change(group(), {"id": "i-1", "port": "80"}, {"id": "i-1", "port": "80"})
    with pytest.raises(ValueError, match="twice"):  # the default port is 80
        change(group(), {"id": "i-1"}, {"id": "i-1", "port": "80"})
    with pytest.raises(ValidationError):
        change(group(), {"id": "i-1", "port": "http"})
    with pytest.raises(ValidationError):
        change(group(), {"id": "", "port": "80"})


def test_a_function_has_no_port() -> None:
    arn = "arn:aws:lambda:ap-northeast-1:123456789012:function:web"
    res = group(target_type="lambda")
    del res.raw["Port"]
    (register,), issues = change(res, {"id": arn})
    assert not issues and register.params["Targets"] == [{"Id": arn}]
