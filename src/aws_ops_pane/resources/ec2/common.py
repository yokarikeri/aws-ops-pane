"""Helpers shared by the EC2 adapters."""

from collections.abc import Iterator
from typing import Any

from aws_ops_pane.core.adapter import FetchContext
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.timefmt import now_utc


def tags_of(raw: dict[str, Any], field: str = "Tags") -> dict[str, str]:
    return {str(tag["Key"]): str(tag.get("Value", "")) for tag in raw.get(field) or []}


def paginate(ctx: FetchContext, operation: str, result_key: str, **params: Any) -> Iterator[Any]:
    """Yield every item of a paginated EC2 describe call."""
    paginator = ctx.client("ec2").get_paginator(operation)
    for page in paginator.paginate(**params):
        yield from page.get(result_key, [])


def ec2_resource(
    type_id: str, id_field: str, raw: dict[str, Any], *, tags_field: str = "Tags"
) -> Resource:
    """Build a ``Resource`` from an EC2 describe item that carries a list of tags."""
    tags = tags_of(raw, tags_field)
    return Resource(
        key=ResourceKey(type_id, str(raw[id_field])),
        raw=raw,
        name=tags.get("Name") or None,
        arn=None,
        tags=tags,
        fetched_at=now_utc(),
    )
