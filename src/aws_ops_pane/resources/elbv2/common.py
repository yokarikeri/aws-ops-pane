"""Helpers shared by the Elastic Load Balancing v2 adapters."""

from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from itertools import batched
from typing import Any

from botocore.exceptions import ClientError

from aws_ops_pane.core.adapter import FetchContext
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.timefmt import now_utc

LOAD_BALANCER = "elbv2.load-balancer"
LISTENER = "elbv2.listener"
RULE = "elbv2.listener-rule"
TARGET_GROUP = "elbv2.target-group"

_TAG_BATCH = 20
"""ARNs that one DescribeTags call accepts."""
_WORKERS = 4
_GONE = frozenset(
    {"LoadBalancerNotFound", "ListenerNotFound", "RuleNotFound", "TargetGroupNotFound"}
)


def paginate(ctx: FetchContext, operation: str, result_key: str, **params: Any) -> Iterator[Any]:
    for page in ctx.client("elbv2").get_paginator(operation).paginate(**params):
        yield from page.get(result_key, [])


def for_each[T, R](items: Sequence[T], fetch: Callable[[T], list[R]]) -> list[R]:
    """Run ``fetch`` for every item in parallel and concatenate the results in order.

    An item deleted since it was listed contributes nothing. Uses its own small pool:
    waiting on the pool that runs the adapters could deadlock.
    """

    def guarded(item: T) -> list[R]:
        try:
            return fetch(item)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in _GONE:
                return []
            raise

    if not items:
        return []
    with ThreadPoolExecutor(max_workers=_WORKERS, thread_name_prefix="fetch-elbv2") as pool:
        return [found for results in pool.map(guarded, items) for found in results]


def fetch_tags(ctx: FetchContext, arns: Sequence[str]) -> dict[str, dict[str, str]]:
    """Tags by ARN. The describe calls do not return them."""

    def fetch(batch: tuple[str, ...]) -> list[Any]:
        response = ctx.client("elbv2").describe_tags(ResourceArns=list(batch))
        return list(response["TagDescriptions"])

    descriptions = for_each(list(batched(arns, _TAG_BATCH, strict=False)), fetch)
    return {
        str(item["ResourceArn"]): {
            str(tag["Key"]): str(tag.get("Value", "")) for tag in item["Tags"]
        }
        for item in descriptions
    }


def tagged(
    ctx: FetchContext, id_field: str, found: Sequence[dict[str, Any]]
) -> list[tuple[dict[str, Any], dict[str, str]]]:
    """Each raw resource with its tags."""
    tags = fetch_tags(ctx, [str(raw[id_field]) for raw in found])
    return [(raw, tags.get(str(raw[id_field]), {})) for raw in found]


def elb_resource(
    type_id: str, arn: str, name: str, raw: dict[str, Any], tags: dict[str, str] | None = None
) -> Resource:
    return Resource(
        key=ResourceKey(type_id, arn),
        raw=raw,
        name=name,
        arn=arn,
        tags=tags or {},
        fetched_at=now_utc(),
    )


# --------------------------------------------------------------------------- actions


def _in_order(actions: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(actions, key=lambda action: int(action.get("Order") or 0))


def _forward_groups(action: dict[str, Any]) -> list[tuple[str, int | None]]:
    """(target group ARN, weight) pairs of a forward action."""
    groups = (action.get("ForwardConfig") or {}).get("TargetGroups") or []
    if groups:
        return [(str(group["TargetGroupArn"]), group.get("Weight")) for group in groups]
    arn = action.get("TargetGroupArn")
    return [(str(arn), None)] if arn else []


def forwarded_to(actions: Iterable[dict[str, Any]] | None) -> list[str]:
    """ARNs of every target group the actions forward to."""
    return [arn for action in _in_order(actions or []) for arn, _weight in _forward_groups(action)]


def _action_text(action: dict[str, Any], graph: ResourceGraph) -> str:
    kind = str(action.get("Type", "?"))
    if kind == "forward":
        groups = _forward_groups(action)
        names = []
        for arn, weight in groups:
            key = ResourceKey(TARGET_GROUP, arn)
            # arn:…:targetgroup/<name>/<id>, for a group that could not be loaded
            name = graph.display_name(key) if graph.get(key) else arn.split("/")[-2]
            names.append(f"{name} ({weight})" if len(groups) > 1 else name)
        return f"forward: {', '.join(names)}"
    if kind == "redirect":
        config = action.get("RedirectConfig") or {}
        url = (
            f"{config.get('Protocol', '#{protocol}')}://{config.get('Host', '#{host}')}"
            f":{config.get('Port', '#{port}')}{config.get('Path', '/#{path}')}"
        )
        query = config.get("Query", "#{query}")
        return f"redirect: {url}{f'?{query}' if query else ''} ({config.get('StatusCode', '?')})"
    if kind == "fixed-response":
        return f"fixed-response: {(action.get('FixedResponseConfig') or {}).get('StatusCode', '?')}"
    return kind


def actions_text(actions: Iterable[dict[str, Any]] | None, graph: ResourceGraph) -> str | None:
    return " > ".join(_action_text(action, graph) for action in _in_order(actions or [])) or None
