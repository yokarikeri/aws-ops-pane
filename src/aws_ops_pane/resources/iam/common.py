"""Helpers shared by the IAM adapters."""

from collections.abc import Iterator
from typing import Any

from aws_ops_pane.core.adapter import FetchContext
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.timefmt import now_utc


def paginate(ctx: FetchContext, operation: str, result_key: str, **params: Any) -> Iterator[Any]:
    """Yield every item of a paginated IAM list call."""
    for page in ctx.client("iam").get_paginator(operation).paginate(**params):
        yield from page.get(result_key, [])


def iam_resource(type_id: str, name_field: str, raw: dict[str, Any]) -> Resource:
    """IAM names are unique within an account, so the name is the id. Lists omit the tags."""
    name = str(raw[name_field])
    return Resource(
        key=ResourceKey(type_id, name),
        raw=raw,
        name=name,
        arn=raw.get("Arn"),
        tags={},
        fetched_at=now_utc(),
    )
