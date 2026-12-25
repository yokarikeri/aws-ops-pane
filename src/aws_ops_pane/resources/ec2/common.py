"""Helpers shared by the EC2 adapters."""

from abc import ABC
from collections.abc import Collection, Iterable, Iterator
from datetime import datetime
from itertools import batched
from typing import Any, ClassVar

from botocore.exceptions import ClientError

from aws_ops_pane.core.adapter import FetchContext, ResourceAdapter
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.mutator import Mutator
from aws_ops_pane.core.timefmt import now_utc
from aws_ops_pane.resources.ec2.tagging import Ec2TagsMutator

_FILTER_LIMIT = 200
"""Values that one EC2 filter accepts."""
_GONE = (".NotFound", ".Malformed")
"""Ends of the error codes for an unknown id. A launch template that never existed, or not in
this account, is called malformed."""
_ARN_KINDS = {"nat-gateway": "natgateway"}
"""Resource types that ARNs spell differently."""


def tags_of(raw: dict[str, Any], field: str = "Tags") -> dict[str, str]:
    return {str(tag["Key"]): str(tag.get("Value", "")) for tag in raw.get(field) or []}


def iso_datetime(value: object) -> datetime | None:
    """Parse the timestamps that EC2 returns as text (``2026-01-02T03:04:05.000Z``)."""
    return datetime.fromisoformat(value) if isinstance(value, str) and value else None


def paginate(ctx: FetchContext, operation: str, result_key: str, **params: Any) -> Iterator[Any]:
    """Yield every item of a paginated EC2 describe call."""
    paginator = ctx.client("ec2").get_paginator(operation)
    for page in paginator.paginate(**params):
        yield from page.get(result_key, [])


def _arn(ctx: FetchContext, type_id: str, resource_id: str, raw: dict[str, Any]) -> str:
    """Most EC2 responses have no ARN. A shared resource belongs to its owner's account."""
    kind = type_id.removeprefix("ec2.")
    account = "" if kind == "image" else raw.get("OwnerId") or ctx.account_id
    return (
        f"arn:{ctx.partition}:ec2:{ctx.region}:{account}:{_ARN_KINDS.get(kind, kind)}/{resource_id}"
    )


def ec2_resource(
    ctx: FetchContext,
    type_id: str,
    id_field: str,
    raw: dict[str, Any],
    *,
    tags_field: str = "Tags",
) -> Resource:
    """Build a ``Resource`` from an EC2 describe item that carries a list of tags."""
    tags = tags_of(raw, tags_field)
    return Resource(
        key=ResourceKey(type_id, str(raw[id_field])),
        raw=raw,
        name=tags.get("Name") or None,
        arn=_arn(ctx, type_id, str(raw[id_field]), raw),
        tags=tags,
        fetched_at=now_utc(),
    )


class Ec2Adapter(ResourceAdapter, ABC):
    """A type read with one ``Describe*`` call."""

    service = "ec2"
    operation: ClassVar[str]
    """boto3 method name."""
    result_key: ClassVar[str]
    id_field: ClassVar[str]
    id_filter: ClassVar[str]
    """Name of the filter on the id. Unlike the id parameters, it skips missing resources."""
    filter_param: ClassVar[str] = "Filters"
    tags_field: ClassVar[str] = "Tags"
    mutator: ClassVar[Mutator[Any] | None] = Ec2TagsMutator()

    def fetch(self, ctx: FetchContext) -> Iterable[Resource]:
        return self.describe(ctx)

    def fetch_ids(self, ctx: FetchContext, ids: Collection[str]) -> Iterable[Resource]:
        for batch in batched(sorted(ids), _FILTER_LIMIT, strict=False):
            yield from self.describe(
                ctx, **{self.filter_param: [{"Name": self.id_filter, "Values": list(batch)}]}
            )

    def describe(self, ctx: FetchContext, **params: Any) -> Iterator[Resource]:
        for raw in self.items(ctx, **params):
            res = ec2_resource(ctx, self.type_id, self.id_field, raw, tags_field=self.tags_field)
            res.name = self.display_name(raw, res.name)
            yield res

    def items(self, ctx: FetchContext, **params: Any) -> Iterator[dict[str, Any]]:
        """The raw resources of the response."""
        return paginate(ctx, self.operation, self.result_key, **params)

    def display_name(self, raw: dict[str, Any], tagged: str | None) -> str | None:
        """``tagged`` is the Name tag."""
        return tagged


class Ec2AdapterById(Ec2Adapter, ABC):
    """For the types to be read one id at a time, because a filter on the id is missing."""

    id_filter = ""
    id_param: ClassVar[str]

    def fetch_ids(self, ctx: FetchContext, ids: Collection[str]) -> Iterable[Resource]:
        for resource_id in sorted(ids):
            try:
                yield from list(self.describe(ctx, **{self.id_param: [resource_id]}))
            except ClientError as exc:
                if not exc.response.get("Error", {}).get("Code", "").endswith(_GONE):
                    raise
