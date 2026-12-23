"""ALB routing: from the load balancer to the health of the targets, one row per rule (CAT-04)."""

from dataclasses import replace

from aws_ops_pane.core.adapter import ColumnDef, ref_column
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.registry import AdapterRegistry
from aws_ops_pane.core.view import ViewDef

_RULE = "elbv2.listener-rule"
_TARGET_GROUP = "elbv2.target-group"
_PRIORITIES = {
    "load_balancer": 90,
    "listener": 85,
    "priority": 80,
    "conditions": 75,
    "action": 40,  # for a forward action, the target group column says the same
}


def alb_routing(registry: AdapterRegistry) -> ViewDef | None:
    rule, group = registry.get(_RULE), registry.get(_TARGET_GROUP)
    if rule is None or group is None:
        return None
    health = next(column for column in group.columns if column.key == "health")

    def group_health(res: Resource, graph: ResourceGraph) -> object:
        """Healthy / total of each target group, in the order of the names beside it."""
        found = [
            health.evaluate(target, graph)
            for ref in graph.refs(res.key).get("target_groups", ())
            if (target := graph.get(ref.key)) is not None
        ]
        return found[0] if len(found) == 1 else found

    return ViewDef(
        id="view.alb-routing",
        title="view.alb-routing",
        category=rule.category,
        row_type=_RULE,
        columns=(
            *(
                replace(column, priority=_PRIORITIES[column.key])
                for column in rule.columns
                if column.key in _PRIORITIES
            ),
            ref_column("target_groups", "col.target_group", "target_groups", priority=70),
            ColumnDef("health", "col.health", group_health, priority=65, min_width=7, max_width=20),
        ),
        default_sort=("load_balancer", "asc"),
    )
