"""Composite views (RES-12, CAT-04)."""

from itertools import groupby
from typing import Any

import pytest

from aws_ops_pane import resources  # noqa: F401  (registers the adapters)
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.registry import registry
from aws_ops_pane.tui.rows import build_rows, sort_rows
from aws_ops_pane.views import all_views
from aws_ops_pane.views.alb_routing import alb_routing
from tests.helpers import make_resource, network_registry

LB, LISTENER, RULE, GROUP = (
    f"elbv2.{name}" for name in ("load-balancer", "listener", "listener-rule", "target-group")
)


def _group(name: str, *states: str) -> Resource:
    health = [
        {"Target": {"Id": f"i-{i}"}, "TargetHealth": {"State": state}}
        for i, state in enumerate(states)
    ]
    raw = {"TargetType": "instance", "TargetHealthDescriptions": health}
    return make_resource(GROUP, f"arn:{name}", raw, name=name)


def _rule(
    rid: str, listener: str, priority: str, action: dict[str, Any], path: str = ""
) -> Resource:
    conditions = [{"Field": "path-pattern", "Values": [path]}] if path else []
    raw = {
        "ListenerArn": listener,
        "Priority": priority,
        "Conditions": conditions,
        "Actions": [action],
    }
    return make_resource(RULE, rid, raw, name=priority)


@pytest.fixture
def graph() -> ResourceGraph:
    def forward(*names: str) -> dict[str, Any]:
        groups = [{"TargetGroupArn": f"arn:{name}", "Weight": 1} for name in names]
        return {"Type": "forward", "ForwardConfig": {"TargetGroups": groups}}

    graph = ResourceGraph()
    for res in (
        make_resource(LB, "arn:web", name="web"),
        make_resource(LISTENER, "arn:l1", {"LoadBalancerArn": "arn:web"}, name="HTTPS:443"),
        _group("api", "healthy", "unhealthy"),
        _group("new", "healthy"),
        _group("site"),
        _rule("r-default", "arn:l1", "default", forward("site")),
        _rule("r-20", "arn:l1", "20", {"Type": "fixed-response"}, "/old"),
        _rule("r-3", "arn:l1", "3", forward("api", "new"), "/api/*"),
    ):
        graph.add(res.key.type_id, [res])
    graph.link(registry.relations_for)
    return graph


def test_one_row_tells_the_whole_route(graph: ResourceGraph) -> None:  # RES-12, CAT-04
    view = alb_routing(registry)
    assert view is not None and view.default_sort is not None
    rows = sort_rows(build_rows(view, graph, view.columns), view.columns, ("priority", "asc"))
    keys = [column.key for column in view.columns]
    shown = [dict(zip(keys, row.cells, strict=True)) for row in rows]
    assert [row["priority"] for row in shown] == ["3", "20", "default"]  # evaluation order
    assert shown[0] == {
        "load_balancer": "web",
        "listener": "HTTPS:443",
        "priority": "3",
        "conditions": "path-pattern: /api/*",
        "action": "forward: api (1), new (1)",
        "target_groups": "api, new",
        "health": "1 / 2, 1 / 1",
    }
    assert (shown[1]["target_groups"], shown[1]["health"]) == ("-", "-")
    assert (shown[2]["target_groups"], shown[2]["health"]) == ("site", "0 / 0")


def test_views_are_grouped_by_category() -> None:  # TUI-01
    views = all_views(registry)
    categories = [category for category, _ in groupby(view.category for view in views)]
    assert len(categories) == len(set(categories))
    assert [view.id for view in views if view.category == "nav.load_balancing"][-1] == (
        "view.alb-routing"
    )
    assert len({view.id for view in views}) == len(views) == len(registry.all()) + 1


def test_no_composite_view_without_its_types() -> None:
    small = network_registry()
    assert [view.id for view in all_views(small)] == [item.type_id for item in small.all()]
