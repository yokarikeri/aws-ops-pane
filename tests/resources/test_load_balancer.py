"""Load balancers, listeners and rules against moto (CAT-02)."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError

from aws_ops_pane.core.graph import LoadState, ResourceGraph
from aws_ops_pane.core.model import ResourceKey
from aws_ops_pane.core.registry import registry
from aws_ops_pane.resources.elbv2.common import actions_text, for_each
from tests.conftest import TEST_REGION
from tests.helpers import make_resource
from tests.resources.helpers import cell, load, name_tag

RULE = "elbv2.listener-rule"


@dataclass
class Stack:
    client: Any
    vpc: str
    subnets: list[str]
    group: str
    balancer: str
    listener: str
    target_group: str


@pytest.fixture
def stack(ec2: Any) -> Iterator[Stack]:
    vpc = ec2.create_vpc(CidrBlock="10.0.0.0/16", TagSpecifications=name_tag("main", "vpc"))
    vpc_id = vpc["Vpc"]["VpcId"]
    subnets = [
        ec2.create_subnet(
            VpcId=vpc_id, CidrBlock=f"10.0.{i}.0/24", AvailabilityZone=f"{TEST_REGION}{zone}"
        )["Subnet"]["SubnetId"]
        for i, zone in enumerate("ac")
    ]
    group = ec2.create_security_group(GroupName="alb", Description="alb", VpcId=vpc_id)["GroupId"]
    client = boto3.client("elbv2")
    balancer = client.create_load_balancer(
        Name="web",
        Subnets=subnets,
        SecurityGroups=[group],
        Scheme="internal",
        Tags=[{"Key": "team", "Value": "web"}],
    )["LoadBalancers"][0]["LoadBalancerArn"]
    target_group = client.create_target_group(
        Name="web-tg", Protocol="HTTP", Port=80, VpcId=vpc_id
    )["TargetGroups"][0]["TargetGroupArn"]
    listener = client.create_listener(
        LoadBalancerArn=balancer,
        Protocol="HTTP",
        Port=80,
        DefaultActions=[{"Type": "forward", "TargetGroupArn": target_group}],
    )["Listeners"][0]["ListenerArn"]
    yield Stack(client, vpc_id, subnets, group, balancer, listener, target_group)


def test_balancer_listener_and_rules(stack: Stack) -> None:  # CAT-02
    stack.client.create_rule(
        ListenerArn=stack.listener,
        Priority=10,
        Conditions=[{"Field": "path-pattern", "Values": ["/old/*"]}],
        Actions=[{"Type": "fixed-response", "FixedResponseConfig": {"StatusCode": "404"}}],
    )
    graph = load()
    balancer = ResourceKey("elbv2.load-balancer", stack.balancer)
    listener = ResourceKey("elbv2.listener", stack.listener)

    for column, expected in {
        "name": "web",
        "type": "application",
        "scheme": "internal",
        "vpc": "main",
        "security_groups": "alb",
        "tags": ["team=web"],
        "azs": [f"{TEST_REGION}a", f"{TEST_REGION}c"],
    }.items():
        assert cell(graph, balancer, column) == expected, column
    assert {ref.key.id for ref in graph.refs(balancer)["subnets"]} == set(stack.subnets)
    group = ResourceKey("ec2.security-group", stack.group)
    assert [ref.key for ref in graph.refs(group)["load_balancers"]] == [balancer]

    res = graph.get(listener)
    assert res is not None and res.name == "HTTP:80"
    assert cell(graph, listener, "load_balancer") == "web"
    assert cell(graph, listener, "port") == 80
    assert cell(graph, listener, "default_action") == "forward: web-tg"
    assert [ref.key.id for ref in graph.refs(listener)["target_groups"]] == [stack.target_group]
    assert [ref.key for ref in graph.refs(balancer)["listeners"]] == [listener]

    rules = {cell(graph, res.key, "priority"): res.key for res in graph.resources(RULE)}
    assert set(rules) == {10, "default"}
    assert cell(graph, rules[10], "load_balancer") == "web"
    assert cell(graph, rules[10], "listener") == "HTTP:80"
    assert cell(graph, rules[10], "conditions") == "path-pattern: /old/*"
    assert cell(graph, rules[10], "action") == "fixed-response: 404"
    assert cell(graph, rules["default"], "conditions") is None
    assert {ref.key for ref in graph.refs(listener)["listener_rules"]} == set(rules.values())


def test_rules_are_not_requested_for_network_load_balancers(stack: Stack, deny: Any) -> None:
    stack.client.delete_load_balancer(LoadBalancerArn=stack.balancer)
    nlb = stack.client.create_load_balancer(Name="nlb", Type="network", Subnets=stack.subnets)
    stack.client.create_listener(
        LoadBalancerArn=nlb["LoadBalancers"][0]["LoadBalancerArn"],
        Protocol="TCP",
        Port=443,
        DefaultActions=[{"Type": "forward", "TargetGroupArn": stack.target_group}],
    )
    deny("DescribeRules")
    graph = load()
    assert [res.name for res in graph.resources("elbv2.listener")] == ["TCP:443"]
    assert graph.status(RULE).state is LoadState.OK and graph.resources(RULE) == ()


@pytest.mark.parametrize(
    ("condition", "text"),
    [
        (
            {"Field": "host-header", "HostHeaderConfig": {"Values": ["a.example", "b.example"]}},
            "host-header: a.example, b.example",
        ),
        (
            {
                "Field": "http-header",
                "HttpHeaderConfig": {"HttpHeaderName": "X-Env", "Values": ["dev"]},
            },
            "http-header X-Env: dev",
        ),
        (
            {
                "Field": "query-string",
                "QueryStringConfig": {"Values": [{"Key": "v", "Value": "2"}, {"Value": "x"}]},
            },
            "query-string: v=2, x",
        ),
        (
            {"Field": "source-ip", "SourceIpConfig": {"Values": ["10.0.0.0/8"]}},
            "source-ip: 10.0.0.0/8",
        ),
        ({"Field": "path-pattern", "RegexValues": ["^/v[0-9]"]}, "path-pattern: ^/v[0-9]"),
    ],
)
def test_condition_summary(condition: dict[str, Any], text: str) -> None:  # CAT-02
    adapter = registry.get(RULE)
    assert adapter is not None
    column = next(col for col in adapter.columns if col.key == "conditions")
    other = {"Field": "http-request-method", "HttpRequestMethodConfig": {"Values": ["GET"]}}
    res = make_resource(RULE, "r", {"Conditions": [condition, other]})
    assert column.evaluate(res, ResourceGraph()) == f"{text} AND http-request-method: GET"


def test_action_summary() -> None:  # CAT-02
    def group(name: str, weight: int) -> dict[str, Any]:
        arn = f"arn:aws:elasticloadbalancing:x:123456789012:targetgroup/{name}/0123"
        return {"TargetGroupArn": arn, "Weight": weight}

    actions = [
        {
            "Type": "forward",
            "Order": 2,
            "ForwardConfig": {"TargetGroups": [group("web", 90), group("canary", 10)]},
        },
        {"Type": "authenticate-oidc", "Order": 1},
    ]
    graph = ResourceGraph()
    assert actions_text(actions, graph) == "authenticate-oidc > forward: web (90), canary (10)"
    redirect = {
        "Type": "redirect",
        "RedirectConfig": {
            "Protocol": "HTTPS",
            "Port": "443",
            "Host": "#{host}",
            "Path": "/#{path}",
            "Query": "#{query}",
            "StatusCode": "HTTP_301",
        },
    }
    expected = "redirect: HTTPS://#{host}:443/#{path}?#{query} (HTTP_301)"
    assert actions_text([redirect], graph) == expected
    assert actions_text(None, graph) is None


def test_items_deleted_meanwhile_are_skipped() -> None:  # RES-07
    def fetch(item: str) -> list[str]:
        if item == "ok":
            return [item]
        raise ClientError({"Error": {"Code": item, "Message": ""}}, "DescribeListeners")

    assert for_each(["ok", "LoadBalancerNotFound", "ok"], fetch) == ["ok", "ok"]
    with pytest.raises(ClientError):
        for_each(["ok", "AccessDenied"], fetch)


@pytest.mark.parametrize(
    ("type_id", "operation"),
    [
        ("elbv2.load-balancer", "DescribeLoadBalancers"),
        ("elbv2.listener", "DescribeListeners"),
        (RULE, "DescribeRules"),
    ],
)
@pytest.mark.usefixtures("stack")
def test_denied(deny: Any, type_id: str, operation: str) -> None:  # RES-07
    deny(operation)
    status = load().status(type_id)
    assert status.state is LoadState.DENIED
    assert status.message == f"Access denied: elasticloadbalancing:{operation}"
