"""Creating and deleting security groups, and the power switch of instances (CAT-05, MUT-15)."""

from typing import Any

import pytest

from aws_ops_pane.core.graph import LoadState, LoadStatus, ResourceGraph
from aws_ops_pane.core.mutator import CREATED, UPDATE
from aws_ops_pane.resources.ec2.power import InstanceMutator
from aws_ops_pane.resources.ec2.rules import SecurityGroupMutator, SecurityGroupSpec
from tests.helpers import make_resource

GROUPS = SecurityGroupMutator()
INSTANCES = InstanceMutator()


def spec(**fields: Any) -> SecurityGroupSpec:
    base = {"group_name": "web", "description": "Web", "vpc_id": "vpc-1", "ingress": []}
    everything = {"protocol": "all", "ports": "all", "destination": "0.0.0.0/0"}
    return SecurityGroupSpec.model_validate({**base, "egress": [everything], "tags": {}, **fields})


def test_new_group_and_its_rules() -> None:
    (create,) = GROUPS.plan_create(spec(tags={"team": "web"})).operations
    assert create.creates == "GroupId" and not create.needs_id
    assert create.params["TagSpecifications"][0]["Tags"] == [{"Key": "team", "Value": "web"}]

    rule = {"protocol": "tcp", "ports": "443", "source": "10.0.0.0/8"}
    dns = {"protocol": "udp", "ports": "53", "destination": "10.0.0.2/32"}
    operations = GROUPS.plan_create(spec(ingress=[rule], egress=[dns])).operations
    assert [operation.api for operation in operations] == [
        "CreateSecurityGroup",
        "AuthorizeSecurityGroupIngress",
        "AuthorizeSecurityGroupEgress",
        "RevokeSecurityGroupEgress",  # what AWS adds to every new group
    ]
    assert all(operation.params["GroupId"] == CREATED for operation in operations[1:])
    assert operations[1].with_id("sg-9").params["GroupId"] == "sg-9"


def test_blank_group_is_in_the_vpc_of_the_selected_one() -> None:
    graph = ResourceGraph()
    near = make_resource("ec2.security-group", "sg-1", {"VpcId": "vpc-7"})
    assert GROUPS.blank(near, graph).vpc_id == "vpc-7"
    assert GROUPS.blank(None, graph).vpc_id == ""


@pytest.mark.parametrize(
    ("fields", "path"),
    [
        ({"group_name": ""}, "group_name"),
        ({"group_name": "sg-web"}, "group_name"),
        ({"group_name": "taken"}, "group_name"),
        ({"description": "日本語"}, "description"),
        ({"vpc_id": "vpc-9"}, "vpc_id"),
    ],
)
def test_what_a_new_group_needs(fields: dict[str, str], path: str) -> None:
    graph = ResourceGraph()
    raw = {"GroupName": "taken", "VpcId": "vpc-1"}
    group = make_resource("ec2.security-group", "sg-1", raw)
    graph.add("ec2.security-group", [group])
    graph.add("ec2.vpc", [make_resource("ec2.vpc", "vpc-1", {})])
    for type_id in ("ec2.security-group", "ec2.vpc"):
        graph.set_status(type_id, LoadStatus(LoadState.OK, count=1))
    blank = GROUPS.blank(None, graph)
    assert not GROUPS.validate(blank, spec(), graph)
    (issue,) = GROUPS.validate(blank, spec(**fields), graph)
    assert (issue.severity, issue.path) == ("error", (path,))


def instance(state: str, **raw: Any) -> Any:
    tags = {"aws:autoscaling:groupName": "web"} if raw.pop("scaled", False) else {}
    res = make_resource("ec2.instance", "i-1", {"State": {"Name": state}, **raw})
    res.tags = tags
    return res


def test_power_actions() -> None:
    graph = ResourceGraph()
    running = instance("running")
    old = INSTANCES.to_spec(running, graph)
    (stop,) = INSTANCES.plan("stop", running, old, old).operations
    assert (stop.api, stop.params, stop.destructive) == (
        "StopInstances",
        {"InstanceIds": ["i-1"]},
        False,
    )
    assert INSTANCES.plan(UPDATE, running, old, old).operations == ()
    assert not INSTANCES.check("stop", running, graph)
    assert INSTANCES.check("start", running, graph)[0].severity == "error"
    assert not INSTANCES.acted("stop", running) and INSTANCES.acted("stop", instance("stopping"))


def test_what_stopping_costs() -> None:
    address = [{"Association": {"IpOwnerId": "amazon"}}]
    issues = INSTANCES.check(
        "stop", instance("running", scaled=True, NetworkInterfaces=address), ResourceGraph()
    )
    assert [issue.severity for issue in issues] == ["warning", "warning"]
