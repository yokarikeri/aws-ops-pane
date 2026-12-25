"""The app's read path against AWS Emulator (DEV-07). Run with ``mise run test:emulator``.

Only operations judged to work are read (docs/specs/09-dev-environment.md §3.6), so the
AMI and hosted zone adapters are left out; moto covers them.
"""

import pytest

from aws_ops_pane import resources  # noqa: F401  (registers the adapters)
from aws_ops_pane.aws.fetcher import enrich, fetch_current, load_graph
from aws_ops_pane.core.graph import LoadState, ResourceGraph
from aws_ops_pane.core.model import ResourceKey
from aws_ops_pane.core.normalize import fingerprint
from aws_ops_pane.core.registry import AdapterRegistry, registry
from tests.aws_stack import USER_DATA, Stack
from tests.emulator.conftest import Connection
from tests.resources.helpers import cell

pytestmark = pytest.mark.emulator

UNVERIFIED_TYPES = {"ec2.image", "route53.hosted-zone"}


@pytest.fixture(scope="module")
def graph(connection: Connection, stack: Stack) -> ResourceGraph:
    verified = AdapterRegistry()
    for adapter in registry.all():
        if adapter.type_id not in UNVERIFIED_TYPES:
            verified.register(type(adapter))
    return load_graph(verified, *connection)


def _refs(graph: ResourceGraph, type_id: str, rid: str, relation: str) -> set[str]:
    return {ref.key.id for ref in graph.refs(ResourceKey(type_id, rid))[relation]}


def test_every_verified_type_loads(graph: ResourceGraph) -> None:
    for adapter in registry.all():
        if adapter.type_id not in UNVERIFIED_TYPES:
            status = graph.status(adapter.type_id)
            assert status.state is LoadState.OK, (adapter.type_id, status)
            assert status.count, adapter.type_id


def test_network(graph: ResourceGraph, stack: Stack) -> None:
    subnet_a, subnet_b = stack.subnets
    assert cell(graph, ResourceKey("ec2.vpc", stack.vpc), "name") == "main"
    assert cell(graph, ResourceKey("ec2.subnet", subnet_a), "vpc") == "main"
    assert _refs(graph, "ec2.vpc", stack.vpc, "subnets") == {subnet_a, subnet_b}
    assert subnet_a in _refs(graph, "ec2.route-table", stack.route_table, "subnets")
    assert _refs(graph, "ec2.network-interface", stack.interface, "subnet") == {subnet_b}
    assert _refs(graph, "ec2.network-interface", stack.interface, "security_groups") == {
        stack.group
    }
    assert graph.get(ResourceKey("ec2.elastic-ip", stack.address)) is not None


def test_compute(graph: ResourceGraph, stack: Stack) -> None:
    key = ResourceKey("ec2.instance", stack.instance)
    assert cell(graph, key, "name") == "web-1"
    assert cell(graph, key, "state") == "running"
    assert _refs(graph, "ec2.instance", stack.instance, "subnet") == {stack.subnets[0]}
    assert _refs(graph, "ec2.instance", stack.instance, "security_groups") == {stack.group}
    assert cell(graph, ResourceKey("ec2.volume", stack.volume), "size") == 2


def test_load_balancing(graph: ResourceGraph, stack: Stack) -> None:
    balancer = ResourceKey("elbv2.load-balancer", stack.balancer)
    assert cell(graph, balancer, "tags") == ["team=web"]
    assert _refs(graph, "elbv2.load-balancer", stack.balancer, "listeners") == {stack.listener}
    rules = _refs(graph, "elbv2.listener", stack.listener, "listener_rules")
    assert stack.rule in rules and len(rules) == 2
    target_group = graph.get(ResourceKey("elbv2.target-group", stack.target_group))
    assert target_group is not None
    health = target_group.raw["TargetHealthDescriptions"]
    assert [item["Target"]["Id"] for item in health] == [stack.instance]


def test_gateways(graph: ResourceGraph, stack: Stack) -> None:  # CAT-06
    table = {
        "route_internet_gateways": stack.internet_gateway,
        "vpc_endpoints": stack.endpoint,
    }
    for relation, target in table.items():
        assert _refs(graph, "ec2.route-table", stack.route_table, relation) == {target}
    assert _refs(graph, "ec2.nat-gateway", stack.nat_gateway, "subnet") == {stack.subnets[0]}
    assert _refs(graph, "ec2.internet-gateway", stack.internet_gateway, "vpc") == {stack.vpc}
    transit = ResourceKey("ec2.transit-gateway", stack.transit_gateway)
    assert cell(graph, transit, "description") == "hub"


def test_scaling_group_and_launch_template(
    connection: Connection, graph: ResourceGraph, stack: Stack
) -> None:  # CAT-07
    group = ResourceKey("autoscaling.group", stack.scaling_group)
    assert cell(graph, group, "max_size") == 2
    assert cell(graph, group, "tags") == ["team=web"]
    assert _refs(graph, group.type_id, group.id, "launch_templates") == {stack.launch_template}
    template = graph.get(ResourceKey("ec2.launch-template", stack.launch_template))
    adapter = registry.get("ec2.launch-template")
    assert template is not None and adapter is not None
    details = enrich(adapter, *connection, template)
    (version,) = details["Versions"]
    assert version["HasUserData"] is True
    assert USER_DATA not in str(details)


def test_certificate_details(
    connection: Connection, graph: ResourceGraph, stack: Stack
) -> None:  # CAT-07
    adapter = registry.get("acm.certificate")
    res = graph.get(ResourceKey("acm.certificate", stack.certificate))
    assert adapter is not None and res is not None
    res.extra = enrich(adapter, *connection, res)
    assert res.extra["Tags"] == {"team": "web"}
    (table,) = adapter.detail_tables(res, graph)
    assert {row[0] for row in table.rows} == {"www.example.com", "example.com"}


def test_role_details(connection: Connection, graph: ResourceGraph, stack: Stack) -> None:
    role = graph.get(ResourceKey("iam.role", stack.role))
    adapter = registry.get("iam.role")
    assert role is not None and adapter is not None
    details = enrich(adapter, *connection, role)
    assert details["Role"]["Tags"] == [{"Key": "team", "Value": "web"}]
    assert [item["PolicyArn"] for item in details["AttachedPolicies"]] == [stack.policy]
    assert details["InlinePolicies"] == ["inline"]
    assert _refs(graph, "iam.instance-profile", stack.role, "roles") == {stack.role}


def test_fetching_by_id_sees_the_same_state(connection: Connection, graph: ResourceGraph) -> None:
    """RES-10, RES-11."""
    for adapter in registry.all():
        if adapter.type_id in {*UNVERIFIED_TYPES, "iam.role", "acm.certificate"}:
            continue  # the lists leave out the tags
        listed = graph.resources(adapter.type_id)[0]
        found = fetch_current(registry, *connection, [listed.key])
        assert fingerprint(adapter, found[listed.key]) == fingerprint(adapter, listed), listed.key
