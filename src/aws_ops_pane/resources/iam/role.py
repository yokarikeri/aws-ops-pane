"""iam.role (docs/specs/08-resource-catalog.md §3.3)."""

import json
from collections.abc import Collection, Iterable, Sequence
from typing import Any

from aws_ops_pane.core.adapter import (
    ColumnDef,
    ColumnKind,
    DetailTable,
    FetchContext,
    ResourceAdapter,
    Scope,
    name_column,
)
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.iam.common import iam_resource, paginate
from aws_ops_pane.resources.iam.tagging import RoleTagsMutator

_TRUST_POLICY = ColumnDef(
    "trust_policy",
    "col.trust_policy",
    lambda res, _graph: json.dumps(
        res.raw.get("AssumeRolePolicyDocument"), indent=2, ensure_ascii=False
    ),
)


def _extra(key: str, *path: str, kind: ColumnKind = "text") -> ColumnDef:
    """A detail field taken from the GetRole response."""

    def value(res: Resource, _graph: ResourceGraph) -> object:
        found: Any = res.extra.get("Role")
        for part in path:
            found = (found or {}).get(part)
        return found

    return ColumnDef(key, f"col.{key}", value, kind=kind)


def _tags(res: Resource, _graph: ResourceGraph) -> list[str]:
    tags = (res.extra.get("Role") or {}).get("Tags") or []
    return sorted(f"{tag['Key']}={tag['Value']}" for tag in tags)


_LAZY_FIELDS = (
    _extra("last_used", "RoleLastUsed", "LastUsedDate", kind="datetime"),
    _extra("last_used_region", "RoleLastUsed", "Region"),
    _extra("permissions_boundary", "PermissionsBoundary", "PermissionsBoundaryArn"),
    ColumnDef("tags", "col.tags", _tags),
)


@register
class RoleAdapter(ResourceAdapter):
    type_id = "iam.role"
    service = "iam"
    title = "view.iam.role"
    category = "nav.iam"
    scope = Scope.GLOBAL
    lazy = True
    volatile_paths = ("RoleLastUsed",)
    mutator = RoleTagsMutator()
    columns = (
        name_column(),
        ColumnDef("path", "col.path", "Path", priority=60),
        ColumnDef("description", "col.description", "Description", priority=50, min_width=12),
        ColumnDef(
            "created_at", "col.created_at", "CreateDate", kind="datetime", priority=40, min_width=20
        ),
        ColumnDef(
            "max_session",
            "col.max_session",
            "MaxSessionDuration",
            kind="number",
            default=False,
        ),
        ColumnDef("arn", "col.arn", "Arn", default=False, max_width=80),
    )

    def fetch(self, ctx: FetchContext) -> Iterable[Resource]:
        for raw in paginate(ctx, "list_roles", "Roles"):
            yield iam_resource(self.type_id, "RoleName", raw)

    def fetch_ids(self, ctx: FetchContext, ids: Collection[str]) -> Iterable[Resource]:
        """Unlike the list, GetRole returns the tags."""
        client = ctx.client("iam")
        for name in sorted(ids):
            try:
                raw = client.get_role(RoleName=name)["Role"]
            except client.exceptions.NoSuchEntityException:
                continue
            res = iam_resource(self.type_id, "RoleName", raw)
            res.tags = {str(tag["Key"]): str(tag["Value"]) for tag in raw.get("Tags") or []}
            yield res

    def enrich(self, ctx: FetchContext, res: Resource) -> dict[str, Any]:
        """ListRoles leaves out the tags, the last use and the policies."""
        name = res.key.id
        return {
            "Role": ctx.client("iam").get_role(RoleName=name)["Role"],
            "AttachedPolicies": list(
                paginate(ctx, "list_attached_role_policies", "AttachedPolicies", RoleName=name)
            ),
            "InlinePolicies": list(
                paginate(ctx, "list_role_policies", "PolicyNames", RoleName=name)
            ),
        }

    def detail_fields(self, res: Resource) -> Sequence[ColumnDef]:
        return (*self.columns, *(_LAZY_FIELDS if res.extra else ()), _TRUST_POLICY)

    def detail_tables(self, res: Resource, graph: ResourceGraph) -> Sequence[DetailTable]:
        if not res.extra:
            return ()
        attached = [
            (str(policy["PolicyName"]), str(policy["PolicyArn"]))
            for policy in res.extra["AttachedPolicies"]
        ]
        inline = [(str(name),) for name in res.extra["InlinePolicies"]]
        return (
            DetailTable(
                "detail.attached_policies", ("col.name", "col.arn"), tuple(sorted(attached))
            ),
            DetailTable("detail.inline_policies", ("col.name",), tuple(sorted(inline))),
        )
