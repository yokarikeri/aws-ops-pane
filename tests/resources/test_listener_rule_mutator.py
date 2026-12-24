"""Creating, editing and deleting listener rules (CAT-05, §4.1)."""

from typing import Any

import pytest
from pydantic import ValidationError

from aws_ops_pane.core.graph import LoadState, LoadStatus, ResourceGraph
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.mutator import Issue, Operation
from aws_ops_pane.resources.elbv2.rules import (
    ListenerRuleMutator,
    ListenerRuleSpec,
    RuleAction,
    RuleCondition,
)
from tests.helpers import make_resource

MUTATOR = ListenerRuleMutator()
PREFIX = "arn:aws:elasticloadbalancing:ap-northeast-1:123456789012"
LISTENER = f"{PREFIX}:listener/app/web/50dc6c495c0c9188/f2f7dc8efc522ab2"
RULE = f"{PREFIX}:listener-rule/app/web/50dc6c495c0c9188/f2f7dc8efc522ab2/9683b2d02a6cabee"
WEB = f"{PREFIX}:targetgroup/web/73e2d6bc24d8a067"
API = f"{PREFIX}:targetgroup/api/83e2d6bc24d8a067"

PATHS = {
    "Field": "path-pattern",
    "Values": ["/b/*", "/a/*"],
    "PathPatternConfig": {"Values": ["/b/*", "/a/*"]},
}
QUERY = {
    "Field": "query-string",
    "Values": [],
    "QueryStringConfig": {"Values": [{"Key": "v", "Value": "1"}, {"Value": "x"}]},
}
HEADER = {
    "Field": "http-header",
    "Values": [],
    "HttpHeaderConfig": {"HttpHeaderName": "X-Env", "Values": ["dev"]},
}
FORWARD = {
    "Type": "forward",
    "TargetGroupArn": WEB,
    "Order": 1,
    "ForwardConfig": {
        "TargetGroups": [{"TargetGroupArn": WEB, "Weight": 1}],
        "TargetGroupStickinessConfig": {"Enabled": False},
    },
}
REDIRECT = {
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
FIXED = {
    "Type": "fixed-response",
    "FixedResponseConfig": {"StatusCode": "503", "ContentType": "text/plain", "MessageBody": "x"},
}
LOGIN = {"Type": "authenticate-oidc", "Order": 1, "AuthenticateOidcConfig": {"Issuer": "x"}}


def rule(priority: str = "10", *, arn: str = RULE, **raw: Any) -> Resource:
    data = {
        "RuleArn": arn,
        "ListenerArn": LISTENER,
        "Priority": priority,
        "Conditions": [PATHS],
        "Actions": [FORWARD],
        "IsDefault": priority == "default",
        **raw,
    }
    res = make_resource("elbv2.listener-rule", arn, data, name=priority)
    res.tags = {}
    return res


def graph(*rules: Resource) -> ResourceGraph:
    found = ResourceGraph()
    found.add("elbv2.listener", [make_resource("elbv2.listener", LISTENER, {})])
    groups = [
        make_resource("elbv2.target-group", arn, {}, name=name)
        for arn, name in ((WEB, "web"), (API, "api"))
    ]
    found.add("elbv2.target-group", groups)
    found.add("elbv2.listener-rule", rules)
    for type_id in ("elbv2.listener", "elbv2.target-group", "elbv2.listener-rule"):
        found.set_status(type_id, LoadStatus(LoadState.OK))
    return found


def change(res: Resource, *others: Resource, **fields: Any) -> tuple[list[Operation], list[Issue]]:
    loaded = graph(res, *others)
    old = MUTATOR.to_spec(res, loaded)
    data = {**old.model_dump(mode="json", exclude_none=True), **fields}
    new = MUTATOR.resolve(res, ListenerRuleSpec.model_validate(data), loaded)
    issues = list(MUTATOR.validate(old, new, loaded))
    return list(MUTATOR.plan("update", res, old, new).operations), issues


@pytest.mark.parametrize("action", [FORWARD, REDIRECT, FIXED], ids=lambda item: item["Type"])
def test_reading_and_writing_agree(action: dict[str, Any]) -> None:
    res = rule(Conditions=[PATHS, QUERY, HEADER], Actions=[action])
    spec = MUTATOR.to_spec(res, ResourceGraph())
    assert spec.action is not None and spec.conditions is not None
    written = spec.action.api()
    config = next(name for name in written if name.endswith("Config"))
    assert written[config] == action[config]
    assert [item.field for item in spec.conditions] == [
        "http-header",
        "path-pattern",
        "query-string",
    ]
    assert spec.conditions[2].values == ("v=1", "x")
    assert change(res) == ([], [])


@pytest.mark.parametrize(
    "raw",
    [
        {"Actions": [LOGIN, FORWARD]},
        {"Transforms": [{"Type": "url-rewrite"}]},
        {"Conditions": [{"Field": "path-pattern", "PathPatternConfig": {"RegexValues": ["^/a"]}}]},
        {
            "Conditions": [
                {"Field": "query-string", "QueryStringConfig": {"Values": [{"Value": "a=b"}]}}
            ]
        },
    ],
    ids=["login", "transform", "regex", "ambiguous-query"],
)
def test_what_cannot_be_written_is_left_alone(raw: dict[str, Any]) -> None:
    res = rule(**raw)
    spec = MUTATOR.to_spec(res, ResourceGraph())
    assert spec.conditions is None and spec.action is None
    assert "cannot be edited" in MUTATOR.notes(res)["priority"][0]
    operations, issues = change(res, tags={"team": "web"})
    assert [operation.api for operation in operations] == ["AddTags"] and not issues
    _, (issue,) = change(res, action={"type": "fixed-response", "status": "503"})
    assert issue.path == ("action",)


def test_edit_conditions_action_and_priority() -> None:
    groups = [{"arn": "web", "weight": "9"}, {"arn": "api", "weight": "1"}]
    (modify, move), issues = change(
        rule(),
        priority="20",
        conditions=[{"field": "host-header", "values": ["example.com"]}],
        action={"type": "forward", "target_groups": groups, "stickiness": "60"},
    )
    assert not issues
    assert modify.api == "ModifyRule" and modify.params["Conditions"] == [
        {"Field": "host-header", "HostHeaderConfig": {"Values": ["example.com"]}}
    ]
    config = modify.params["Actions"][0]["ForwardConfig"]
    assert config == {
        "TargetGroups": [
            {"TargetGroupArn": API, "Weight": 1},
            {"TargetGroupArn": WEB, "Weight": 9},
        ],
        "TargetGroupStickinessConfig": {"Enabled": True, "DurationSeconds": 60},
    }
    assert move.params == {"RulePriorities": [{"RuleArn": RULE, "Priority": 20}]}


def test_priorities_and_the_default_rule() -> None:
    other = rule("20", arn=f"{RULE}0")
    assert change(rule(), other, priority="20")[1][0].path == ("priority",)
    default = rule("default", Conditions=[])
    assert change(default) == ([], [])
    assert change(default, priority="5")[1][0].path == ("priority",)
    assert MUTATOR.check("delete", default, graph())[0].severity == "error"
    assert not MUTATOR.check("delete", rule(), graph())
    old = MUTATOR.to_spec(rule(), graph())
    (delete,) = MUTATOR.plan("delete", rule(), old, old).operations
    assert delete.destructive and delete.params == {"RuleArn": RULE}


def test_create() -> None:
    loaded = graph(rule("10"), rule("35", arn=f"{RULE}0"))
    blank = MUTATOR.blank(rule("10"), loaded)
    assert (blank.listener_arn, blank.priority) == (LISTENER, "45")
    issues = MUTATOR.validate(blank, blank, loaded)
    assert [issue.path for issue in issues] == [("conditions",)]
    condition = RuleCondition(field="path-pattern", values=("/new/*",))
    new = blank.model_copy(update={"conditions": (condition,), "tags": {"team": "web"}})
    assert not MUTATOR.validate(blank, new, loaded)
    (create,) = MUTATOR.plan_create(new).operations
    assert create.created_id({"Rules": [{"RuleArn": "arn:x"}]}) == "arn:x"
    assert create.params["Priority"] == 45 and create.params["ListenerArn"] == LISTENER
    assert create.params["Tags"] == [{"Key": "team", "Value": "web"}]
    assert MUTATOR.new_name(new) == "priority-45"


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"type": "forward"}, "target_groups"),
        ({"type": "forward", "target_groups": [{"arn": "a"}], "body": "x"}, "cannot be used"),
        ({"type": "forward", "target_groups": [{"arn": "a"}, {"arn": "a"}]}, "twice"),
        ({"type": "redirect"}, "never end"),
        ({"type": "redirect", "protocol": "https"}, "protocol must be"),
        ({"type": "redirect", "port": "0"}, "port must be"),
        ({"type": "redirect", "host": "example.com", "status": "307"}, "301 or 302"),
        ({"type": "fixed-response", "status": "302"}, "2XX"),
        ({"type": "fixed-response", "status": "200", "content_type": "x"}, "content_type"),
        ({"type": "fixed-response", "status": "200", "body": "x" * 1025}, "1024"),
    ],
)
def test_wrong_actions(fields: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        RuleAction.model_validate(fields)


@pytest.mark.parametrize(
    ("conditions", "message"),
    [
        ([{"field": "path", "values": ["/"]}], "field must be"),
        ([{"field": "path-pattern", "values": []}], "at least one value"),
        ([{"field": "path-pattern", "values": ["a"]}], "start with /"),
        ([{"field": "http-header", "values": ["a"]}], "name is required"),
        ([{"field": "source-ip", "values": ["10.0.0.1/8"]}], "host bits"),
        ([{"field": "path-pattern", "values": [f"/{i}" for i in range(6)]}], "at most 5"),
        ([{"field": "path-pattern", "values": ["/a"]}] * 2, "only once"),
    ],
)
def test_wrong_conditions(conditions: list[dict[str, Any]], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        change(rule(), conditions=conditions)


def test_the_type_of_a_fixed_response_has_a_default() -> None:
    spec = RuleAction.model_validate({"type": "fixed-response", "status": "200"})
    assert spec.api()["FixedResponseConfig"] == {"StatusCode": "200", "ContentType": "text/plain"}


def test_unknown_names() -> None:
    action = {"type": "forward", "target_groups": [{"arn": "nope"}]}
    with pytest.raises(ValueError, match="nope"):
        change(rule(), action=action)
    action = {"type": "forward", "target_groups": [{"arn": f"{WEB}0"}]}
    assert change(rule(), action=action)[1][0].severity == "warning"
