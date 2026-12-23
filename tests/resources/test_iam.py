"""Instance profiles and roles against moto (CAT-03)."""

import json
from datetime import datetime
from typing import Any

import boto3
import pytest

from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.fetcher import load_graph
from aws_ops_pane.core.graph import LoadState
from aws_ops_pane.core.model import ResourceKey
from aws_ops_pane.core.registry import registry
from tests.resources.helpers import CONTEXT, cell, load

TRUST = {
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Principal": {"Service": "ec2.amazonaws.com"},
            "Action": "sts:AssumeRole",
        }
    ],
}


def _role(iam: Any, name: str) -> None:
    iam.create_role(
        RoleName=name,
        Path="/team/",
        Description="Web servers",
        AssumeRolePolicyDocument=json.dumps(TRUST),
    )


def test_instance_to_profile_to_role(ec2: Any) -> None:  # CAT-03
    iam = boto3.client("iam")
    _role(iam, "web-role")
    iam.create_instance_profile(InstanceProfileName="web", Path="/team/")
    iam.add_role_to_instance_profile(InstanceProfileName="web", RoleName="web-role")
    launched = ec2.run_instances(
        ImageId="ami-12c6146b", MinCount=1, MaxCount=1, IamInstanceProfile={"Name": "web"}
    )
    instance = ResourceKey("ec2.instance", launched["Instances"][0]["InstanceId"])

    graph = load()
    profile, role = ResourceKey("iam.instance-profile", "web"), ResourceKey("iam.role", "web-role")
    (ref,) = graph.refs(instance)["instance_profile"]
    assert ref.key == profile and ref.resolved
    assert [ref.key for ref in graph.refs(profile)["roles"]] == [role]
    assert [ref.key for ref in graph.refs(role)["instance_profiles"]] == [profile]
    assert [ref.key for ref in graph.refs(profile)["instances"]] == [instance]

    assert cell(graph, profile, "roles") == "web-role"
    assert cell(graph, role, "path") == "/team/"
    assert cell(graph, role, "description") == "Web servers"
    assert isinstance(cell(graph, role, "created_at"), datetime)
    res = graph.get(role)
    assert res is not None and res.arn == "arn:aws:iam::123456789012:role/team/web-role"


@pytest.mark.usefixtures("ec2")
def test_global_types_are_kept_across_regions(deny: Any) -> None:  # CTX §3.5
    _role(boto3.client("iam"), "kept")
    first = load()
    deny("ListRoles")  # a second call would now fail
    clients = ClientFactory(None, "us-east-1")
    second = load_graph(registry, clients, CONTEXT, previous=first)
    assert second.resources("iam.role") == first.resources("iam.role")
    assert second.status("iam.role") == first.status("iam.role")  # keeps its fetch time
    vpcs = {res.key for res in first.resources("ec2.vpc")}
    assert vpcs.isdisjoint(res.key for res in second.resources("ec2.vpc"))  # regional: fetched

    denied = load()
    assert denied.status("iam.role").state is LoadState.DENIED
    retried = load_graph(registry, clients, CONTEXT, previous=denied)
    assert retried.status("iam.role").state is LoadState.DENIED  # tried again, not carried over


@pytest.mark.parametrize(
    ("type_id", "operation"),
    [("iam.role", "ListRoles"), ("iam.instance-profile", "ListInstanceProfiles")],
)
@pytest.mark.usefixtures("ec2")
def test_empty_and_denied(deny: Any, type_id: str, operation: str) -> None:  # RES-07
    graph = load()
    assert graph.resources(type_id) == () and graph.status(type_id).state is LoadState.OK
    deny(operation)
    status = load().status(type_id)
    assert status.message == f"Access denied: iam:{operation}"
