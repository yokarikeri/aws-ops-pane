"""elbv2.listener-rule (docs/specs/08-resource-catalog.md §3.2)."""

from collections.abc import Collection, Iterable
from typing import Any

from aws_ops_pane.core.adapter import (
    ColumnDef,
    FetchContext,
    RelationDef,
    ResourceAdapter,
    ref_column,
    tags_column,
)
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.elbv2.common import (
    LISTENER,
    LOAD_BALANCER,
    RULE,
    TARGET_GROUP,
    actions_text,
    elb_resource,
    for_each,
    forwarded_to,
    paginate,
    tagged,
)
from aws_ops_pane.resources.elbv2.rules import ListenerRuleMutator

_CONDITION_CONFIGS = (
    "HostHeader",
    "HttpHeader",
    "HttpRequestMethod",
    "PathPattern",
    "QueryString",
    "SourceIp",
)


def _listener_arn(rule_arn: str) -> str:
    """``…:listener-rule/app/<name>/<lb>/<listener>/<rule>`` without the last part."""
    return rule_arn.rpartition("/")[0].replace(":listener-rule/", ":listener/", 1)


def _load_balancer(res: Resource, graph: ResourceGraph) -> str | None:
    listener = graph.get(ResourceKey(LISTENER, str(res.raw["ListenerArn"])))
    if listener is None:
        return None
    return graph.display_name(ResourceKey(LOAD_BALANCER, str(listener.raw["LoadBalancerArn"])))


def _priority(res: Resource, _graph: ResourceGraph) -> int | str:
    """A number, so that rules sort in evaluation order, or ``default``."""
    priority = str(res.raw.get("Priority", ""))
    return int(priority) if priority.isdigit() else priority


def _condition_text(condition: dict[str, Any]) -> str:
    field = str(condition.get("Field", "?"))
    config: dict[str, Any] = next(
        (value for key, value in condition.items() if key.endswith("Config") and value), {}
    )
    values: list[Any] = (
        config.get("Values")
        or config.get("RegexValues")
        or condition.get("Values")
        or condition.get("RegexValues")
        or []
    )
    shown = [
        "=".join(filter(None, (value.get("Key"), value.get("Value"))))  # query-string
        if isinstance(value, dict)
        else str(value)
        for value in values
    ]
    if header := config.get("HttpHeaderName"):
        field = f"{field} {header}"
    return f"{field}: {', '.join(shown)}"


def _conditions(res: Resource, _graph: ResourceGraph) -> str | None:
    return " AND ".join(map(_condition_text, res.raw.get("Conditions") or [])) or None


@register
class ListenerRuleAdapter(ResourceAdapter):
    type_id = RULE
    service = "elbv2"
    title = "view.elbv2.listener-rule"
    category = "nav.load_balancing"
    mutator = ListenerRuleMutator()
    depends_on = (LOAD_BALANCER, LISTENER)
    columns = (
        ColumnDef(
            "load_balancer",
            "col.load_balancer",
            _load_balancer,
            kind="ref",
            priority=90,
            min_width=14,
            max_width=28,
            truncate="middle",
        ),
        ref_column("listener", "col.listener", "listener", priority=85),
        ColumnDef("priority", "col.priority", _priority, priority=80, max_width=8),
        ColumnDef("conditions", "col.conditions", _conditions, min_width=20, max_width=60),
        ColumnDef(
            "action",
            "col.action",
            lambda res, graph: actions_text(res.raw.get("Actions"), graph),
            priority=60,
            min_width=20,
            max_width=60,
        ),
        ColumnDef("is_default", "col.is_default", "IsDefault", kind="bool", default=False),
        ColumnDef("arn", "col.arn", "RuleArn", default=False, max_width=80),
        tags_column(),
    )
    relations = (
        RelationDef("listener", LISTENER, "ListenerArn", reverse="listener_rules"),
        RelationDef(
            "target_groups",
            TARGET_GROUP,
            lambda res, _graph: forwarded_to(res.raw.get("Actions")),
            reverse="listener_rules",
        ),
    )

    set_like_paths = (
        "Actions[].ForwardConfig.TargetGroups",
        "Conditions",
        "Conditions[].Values",
        *(f"Conditions[].{name}Config.Values" for name in _CONDITION_CONFIGS),
    )

    def fetch(self, ctx: FetchContext) -> Iterable[Resource]:
        # Rules are a feature of application load balancers only.
        application = {
            res.key.id for res in ctx.loaded(LOAD_BALANCER) if res.raw.get("Type") == "application"
        }
        listeners = [
            res for res in ctx.loaded(LISTENER) if res.raw["LoadBalancerArn"] in application
        ]
        found = for_each(
            listeners, lambda listener: self._describe(ctx, ListenerArn=listener.key.id)
        )
        return self._resources(ctx, found)

    def fetch_ids(self, ctx: FetchContext, ids: Collection[str]) -> Iterable[Resource]:
        found = for_each(sorted(ids), lambda arn: self._describe(ctx, RuleArns=[arn]))
        return self._resources(ctx, found)

    def _describe(self, ctx: FetchContext, **params: Any) -> list[Any]:
        return list(paginate(ctx, "describe_rules", "Rules", **params))

    def _resources(self, ctx: FetchContext, found: list[Any]) -> list[Resource]:
        return [
            elb_resource(
                self.type_id,
                raw["RuleArn"],
                str(raw["Priority"]),
                {**raw, "ListenerArn": _listener_arn(raw["RuleArn"])},
                tags,
            )
            for raw, tags in tagged(ctx, "RuleArn", found)
        ]
