"""Creating, editing and deleting listener rules (CAT-05, §4.1)."""

import re
from collections.abc import Mapping, Sequence
from ipaddress import ip_network
from typing import Annotated, Any, Literal, Self

from pydantic import AfterValidator, Field, ValidationError, model_validator

from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.mutator import (
    CREATE,
    DELETE,
    UPDATE,
    Issue,
    Operation,
    Path,
    Plan,
    Spec,
    SpecField,
)
from aws_ops_pane.resources.elbv2.common import LISTENER, RULE, TARGET_GROUP
from aws_ops_pane.resources.elbv2.tagging import ElbTagApi
from aws_ops_pane.resources.tags import TagsSpec, tag_list, user_tags

DEFAULT = "default"
_MAX_PRIORITY = 50000
_MAX_VALUES = 5
_MAX_GROUPS = 5
_MAX_BODY = 1024
_HEADER = "http-header"
_QUERY = "query-string"
_CONFIGS = {
    "host-header": "HostHeaderConfig",
    "path-pattern": "PathPatternConfig",
    "http-request-method": "HttpRequestMethodConfig",
    "source-ip": "SourceIpConfig",
    _HEADER: "HttpHeaderConfig",
    _QUERY: "QueryStringConfig",
}
_REPEATABLE = (_HEADER, _QUERY)
_LIST_LIMITS = {"host-header": 128, "path-pattern": 128, "http-request-method": 40, _HEADER: 128}
_CONTENT_TYPES = (
    "text/plain",
    "text/css",
    "text/html",
    "application/javascript",
    "application/json",
)


# --------------------------------------------------------------------------- the spec


class RuleCondition(Spec):
    field: str
    name: str | None = None
    values: tuple[str, ...]

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.field not in _CONFIGS:
            raise ValueError(t("mutation.rule.field", fields=" | ".join(_CONFIGS)))
        if bool(self.name) != (self.field == _HEADER):
            raise ValueError(t("mutation.rule.header_name"))
        if not self.values or not all(self.values):
            raise ValueError(t("mutation.rule.no_values", field=self.field))
        limit = _LIST_LIMITS.get(self.field)
        if limit and any(len(value) > limit for value in self.values):
            raise ValueError(t("mutation.rule.too_long", field=self.field, max=limit))
        if self.field == "source-ip":
            for value in self.values:
                ip_network(value)  # its message says what is wrong
        if self.field == "path-pattern" and not all(v[0] in "/*?" for v in self.values):
            raise ValueError(t("mutation.rule.path"))
        object.__setattr__(self, "values", tuple(sorted(set(self.values))))  # frozen
        return self

    def api(self) -> dict[str, Any]:
        config: dict[str, Any] = {"Values": list(self.values)}
        if self.field == _QUERY:
            pairs = [value.partition("=") for value in self.values]
            config["Values"] = [
                {"Key": key, "Value": value} if equals else {"Value": key}
                for key, equals, value in pairs
            ]
        if self.name:
            config["HttpHeaderName"] = self.name
        return {"Field": self.field, _CONFIGS[self.field]: config}


class WeightedGroup(Spec):
    arn: str
    """A name is accepted, too; ``resolve`` turns it into the ARN."""
    weight: int = Field(default=1, ge=0, le=999)


class RuleAction(Spec):
    type: Literal["forward", "redirect", "fixed-response"]
    # forward
    target_groups: tuple[WeightedGroup, ...] | None = None
    stickiness: int | None = Field(default=None, ge=1, le=604800)
    # redirect
    protocol: str | None = None
    host: str | None = None
    port: str | None = None
    path: str | None = None
    query: str | None = None
    # redirect and fixed-response
    status: str | None = None
    # fixed-response
    content_type: str | None = None
    body: str | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        allowed = {
            "forward": {"target_groups", "stickiness"},
            "redirect": {"protocol", "host", "port", "path", "query", "status"},
            "fixed-response": {"status", "content_type", "body"},
        }[self.type]
        given = {name for name, value in self if value is not None} - {"type"}
        if wrong := sorted(given - allowed):
            raise ValueError(t("mutation.rule.not_for", fields=", ".join(wrong), type=self.type))
        getattr(self, f"_check_{self.type.partition('-')[0]}")()
        return self

    def _set(self, **values: Any) -> None:
        for name, value in values.items():
            object.__setattr__(self, name, value)  # frozen

    def _check_forward(self) -> None:
        groups = self.target_groups or ()
        if not 1 <= len(groups) <= _MAX_GROUPS or not all(group.arn for group in groups):
            raise ValueError(t("mutation.rule.groups", max=_MAX_GROUPS))
        if len({group.arn for group in groups}) != len(groups):
            raise ValueError(t("mutation.rule.same_group"))
        if len(groups) == 1:  # a weight only matters next to another one
            groups = (groups[0].model_copy(update={"weight": 1}),)
        self._set(target_groups=tuple(sorted(groups, key=lambda group: group.arn)))

    def _check_redirect(self) -> None:
        self._set(
            protocol=(self.protocol or "#{protocol}"),
            host=self.host or "#{host}",
            port=self.port or "#{port}",
            path=self.path or "/#{path}",
            query="#{query}" if self.query is None else self.query,
            status=self.status or "301",
        )
        if self.protocol not in ("HTTP", "HTTPS", "#{protocol}"):
            raise ValueError(t("mutation.rule.protocol"))
        if self.port != "#{port}" and not _is_number(self.port, 1, 65535):
            raise ValueError(t("mutation.rule.port"))
        if not str(self.path).startswith("/"):
            raise ValueError(t("mutation.rule.path"))
        if self.status not in ("301", "302"):
            raise ValueError(t("mutation.rule.redirect_status"))
        kept = (self.protocol, self.host, self.port, self.path)
        if kept == ("#{protocol}", "#{host}", "#{port}", "/#{path}"):
            raise ValueError(t("mutation.rule.loop"))

    def _check_fixed(self) -> None:
        if not re.match(r"^[245]\d\d$", self.status or ""):
            raise ValueError(t("mutation.rule.fixed_status"))
        # AWS fills in the type as well, so leaving it out must mean the same.
        self._set(content_type=self.content_type or _CONTENT_TYPES[0], body=self.body or None)
        if self.content_type not in _CONTENT_TYPES:
            raise ValueError(t("mutation.rule.content_type", types=" | ".join(_CONTENT_TYPES)))
        if len((self.body or "").encode()) > _MAX_BODY:
            raise ValueError(t("mutation.rule.too_long", field="body", max=_MAX_BODY))

    def api(self) -> dict[str, Any]:
        if self.type == "forward":
            groups = [
                {"TargetGroupArn": group.arn, "Weight": group.weight}
                for group in self.target_groups or ()
            ]
            stickiness: dict[str, Any] = {"Enabled": self.stickiness is not None}
            if self.stickiness is not None:
                stickiness["DurationSeconds"] = self.stickiness
            config: dict[str, Any] = {
                "TargetGroups": groups,
                "TargetGroupStickinessConfig": stickiness,
            }
            return {"Type": self.type, "ForwardConfig": config}
        if self.type == "redirect":
            config = {
                "Protocol": self.protocol,
                "Host": self.host,
                "Port": self.port,
                "Path": self.path,
                "Query": self.query,
                "StatusCode": f"HTTP_{self.status}",
            }
            return {"Type": self.type, "RedirectConfig": config}
        optional = {"ContentType": self.content_type, "MessageBody": self.body}
        fixed = {name: value for name, value in optional.items() if value}
        return {"Type": self.type, "FixedResponseConfig": {"StatusCode": self.status, **fixed}}


def _is_number(text: str | None, low: int, high: int) -> bool:
    return bool(text and text.isascii() and text.isdigit() and low <= int(text) <= high)


def _priority(value: str) -> str:
    text = value.strip()
    if text != DEFAULT and not _is_number(text, 1, _MAX_PRIORITY):
        raise ValueError(t("mutation.rule.priority", max=_MAX_PRIORITY))
    return text if text == DEFAULT else str(int(text))


def _conditions(conditions: tuple[RuleCondition, ...] | None) -> Any:
    if conditions is None:
        return None
    fields = [item.field for item in conditions if item.field not in _REPEATABLE]
    for field in fields:
        if fields.count(field) > 1:
            raise ValueError(t("mutation.rule.repeated", field=field))
    if sum(len(item.values) for item in conditions) > _MAX_VALUES:
        raise ValueError(t("mutation.rule.many_values", max=_MAX_VALUES))
    return tuple(sorted(conditions, key=lambda item: (item.field, item.name or "", item.values)))


class ListenerRuleSpec(TagsSpec):
    listener_arn: Annotated[str, SpecField("spec.elbv2.listener-rule.listener_arn", read_only=True)]
    priority: Annotated[
        str, SpecField("spec.elbv2.listener-rule.priority"), AfterValidator(_priority)
    ]
    conditions: Annotated[
        tuple[RuleCondition, ...] | None,
        SpecField("spec.elbv2.listener-rule.conditions"),
        AfterValidator(_conditions),
    ] = None
    """None if this rule has something that cannot be written here."""
    action: Annotated[RuleAction | None, SpecField("spec.elbv2.listener-rule.action")] = None


# --------------------------------------------------------------------------- reading


def _read_condition(raw: Mapping[str, Any]) -> RuleCondition:
    """Raises ValueError if the condition would not survive being written back."""
    field = str(raw.get("Field"))
    name = _CONFIGS.get(field, "")
    config = dict(raw.get(name) or {})
    if not config and raw.get("Values"):
        config = {"Values": raw["Values"]}
    values = config.get("Values") or []
    if field == _QUERY:
        values = ["=".join(filter(None, (v.get("Key"), v.get("Value")))) for v in values]
    found = RuleCondition(field=field, name=config.get("HttpHeaderName"), values=tuple(values))
    if _sorted(found.api()[name]) != _sorted(config) or raw.get("RegexValues"):
        raise ValueError(field)
    return found


def _sorted(config: Mapping[str, Any]) -> dict[str, Any]:
    filled = {name: value for name, value in config.items() if value}
    filled["Values"] = sorted(
        str(sorted(value.items()) if isinstance(value, dict) else value)
        for value in filled.get("Values", [])
    )
    return filled


def _read_action(actions: Sequence[Mapping[str, Any]]) -> RuleAction:
    """Raises ValueError for authentication steps and whatever else AWS adds."""
    if len(actions) != 1:
        raise ValueError("actions")
    (raw,) = actions
    kind = raw.get("Type")
    if kind == "forward":
        config = raw.get("ForwardConfig") or {
            "TargetGroups": [{"TargetGroupArn": raw.get("TargetGroupArn")}]
        }
        groups = config["TargetGroups"]
        sticky = config.get("TargetGroupStickinessConfig") or {}
        return RuleAction(
            type="forward",
            target_groups=tuple(
                WeightedGroup(arn=group["TargetGroupArn"], weight=group.get("Weight", 1))
                for group in groups
            ),
            stickiness=sticky.get("DurationSeconds") if sticky.get("Enabled") else None,
        )
    if kind == "redirect":
        config = raw["RedirectConfig"]
        names = ("Protocol", "Host", "Port", "Path", "Query")
        return RuleAction(
            type="redirect",
            status=config["StatusCode"].removeprefix("HTTP_"),
            **{name.lower(): config.get(name) for name in names},
        )
    if kind == "fixed-response":
        config = raw["FixedResponseConfig"]
        return RuleAction(
            type="fixed-response",
            status=config["StatusCode"],
            content_type=config.get("ContentType"),
            body=config.get("MessageBody"),
        )
    raise ValueError(str(kind))


def _routing(res: Resource) -> dict[str, Any]:
    """Conditions and action, or nothing if one of them cannot be written here."""
    if res.raw.get("IsDefault") or res.raw.get("Transforms"):
        return {}
    try:
        return {
            "conditions": tuple(map(_read_condition, res.raw.get("Conditions") or [])),
            "action": _read_action(res.raw.get("Actions") or []),
        }
    except ValidationError, ValueError, KeyError, TypeError:
        return {}


# --------------------------------------------------------------------------- the mutator


class ListenerRuleMutator(ElbTagApi[ListenerRuleSpec]):
    spec_model = ListenerRuleSpec
    actions = frozenset({CREATE, UPDATE, DELETE})

    def to_spec(self, res: Resource, graph: ResourceGraph) -> ListenerRuleSpec:
        return ListenerRuleSpec(
            listener_arn=res.raw.get("ListenerArn", ""),
            priority=str(res.raw.get("Priority", DEFAULT)),
            tags=user_tags(res),
            **_routing(res),
        )

    def notes(self, res: Resource) -> Mapping[str, Sequence[str]]:
        notes = dict(super().notes(res))
        if not _routing(res):
            key = "default_rule" if res.raw.get("IsDefault") else "partly"
            notes["priority"] = [t(f"spec.elbv2.listener-rule.{key}")]
        return notes

    def blank(self, near: Resource | None, graph: ResourceGraph) -> ListenerRuleSpec:
        """On the listener of the selected rule, after its last one."""
        listeners = graph.resources(LISTENER)
        listener = near.raw.get("ListenerArn") if near is not None else None
        if not listener and len(listeners) == 1:
            listener = listeners[0].key.id
        used = [int(p) for p in self._priorities(str(listener), graph) if p.isdigit()]
        action = _routing(near).get("action") if near is not None else None
        example = RuleAction(type="fixed-response", status="404", content_type="text/plain")
        return ListenerRuleSpec(
            listener_arn=listener or "",
            priority=str(min(max(used, default=0) + 10, _MAX_PRIORITY)),
            conditions=(),
            action=action or example,
            tags={},
        )

    @staticmethod
    def _priorities(listener: str, graph: ResourceGraph) -> dict[str, ResourceKey]:
        return {
            str(rule.raw.get("Priority")): rule.key
            for rule in graph.resources(RULE)
            if rule.raw.get("ListenerArn") == listener
        }

    def resolve(
        self, current: Resource | None, new: ListenerRuleSpec, graph: ResourceGraph
    ) -> ListenerRuleSpec:
        """Target groups may be written by name."""
        if new.action is None or new.action.target_groups is None:
            return new
        by_name = {group.name: group.key.id for group in graph.resources(TARGET_GROUP)}
        groups = []
        for group in new.action.target_groups:
            arn = group.arn if group.arn.startswith("arn:") else by_name.get(group.arn)
            if arn is None:
                raise ValueError(t("mutation.rule.unknown_group", name=group.arn))
            groups.append(group.model_copy(update={"arn": arn}))
        action = RuleAction.model_validate(
            {**new.action.model_dump(exclude_none=True), "target_groups": tuple(groups)}
        )
        return new.model_copy(update={"action": action})

    def validate(
        self, old: ListenerRuleSpec, new: ListenerRuleSpec, graph: ResourceGraph
    ) -> Sequence[Issue]:
        def error(path: Path, key: str, **values: object) -> Issue:
            return Issue("error", t(key, **values), path)

        issues = []
        for name in ("conditions", "action"):
            before, after = getattr(old, name), getattr(new, name)
            if (before is None) != (after is None):
                key = "mutation.error.missing" if after is None else "mutation.rule.not_editable"
                issues.append(error((name,), key))
        if new.conditions == ():
            issues.append(error(("conditions",), "mutation.rule.no_condition"))
        if (old.priority == DEFAULT) != (new.priority == DEFAULT):
            issues.append(error(("priority",), "mutation.rule.default_priority"))
        creating = old.conditions == ()
        if not new.listener_arn:
            issues.append(error(("listener_arn",), "mutation.error.missing"))
        elif creating and graph.get(ResourceKey(LISTENER, new.listener_arn)) is None:
            issues.append(error(("listener_arn",), "mutation.rule.unknown_listener"))
        taken = self._priorities(new.listener_arn, graph).get(new.priority)
        if taken is not None and (creating or new.priority != old.priority):
            issues.append(error(("priority",), "mutation.rule.taken", priority=new.priority))
        for group in (new.action.target_groups if new.action else None) or ():
            known = graph.get(ResourceKey(TARGET_GROUP, group.arn))
            if graph.is_loaded(TARGET_GROUP) and known is None:
                message = t("mutation.rule.unknown_group", name=group.arn)
                issues.append(Issue("warning", message))
        return issues

    def new_name(self, new: ListenerRuleSpec) -> str:
        return f"priority-{new.priority}"

    def plan_create(self, new: ListenerRuleSpec) -> Plan:
        assert new.action is not None
        params: dict[str, Any] = {
            "ListenerArn": new.listener_arn,
            "Priority": int(new.priority),
            "Conditions": [condition.api() for condition in new.conditions or ()],
            "Actions": [new.action.api()],
        }
        if new.tags:
            params["Tags"] = tag_list(new.tags)
        text = t("mutation.rule.create", priority=new.priority)
        return Plan((Operation("elbv2", "CreateRule", params, text, creates="Rules[0].RuleArn"),))

    def check(self, action: str, current: Resource, graph: ResourceGraph) -> Sequence[Issue]:
        if current.raw.get("IsDefault"):
            return [Issue("error", t("mutation.rule.default"))]
        return ()

    def plan(
        self, action: str, current: Resource, old: ListenerRuleSpec, new: ListenerRuleSpec
    ) -> Plan:
        arn = current.key.id
        if action == DELETE:
            text = t("mutation.rule.delete", priority=old.priority)
            return Plan(
                (Operation("elbv2", "DeleteRule", {"RuleArn": arn}, text, destructive=True),)
            )
        operations = []
        changed: dict[str, Any] = {}
        if new.conditions is not None and new.conditions != old.conditions:
            changed["Conditions"] = [condition.api() for condition in new.conditions]
        if new.action is not None and new.action != old.action:
            changed["Actions"] = [new.action.api()]
        if changed:
            text = t("mutation.rule.modify")
            operations.append(Operation("elbv2", "ModifyRule", {"RuleArn": arn, **changed}, text))
        if new.priority != old.priority:
            priorities = [{"RuleArn": arn, "Priority": int(new.priority)}]
            text = t("mutation.rule.move", old=old.priority, new=new.priority)
            params = {"RulePriorities": priorities}
            operations.append(Operation("elbv2", "SetRulePriorities", params, text))
        return Plan((*operations, *self.tag_operations(current, old, new)))
