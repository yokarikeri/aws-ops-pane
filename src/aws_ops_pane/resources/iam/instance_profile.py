"""iam.instance-profile (docs/specs/08-resource-catalog.md §3.3)."""

from collections.abc import Iterable

from aws_ops_pane.core.adapter import (
    ColumnDef,
    FetchContext,
    RelationDef,
    ResourceAdapter,
    Scope,
    name_column,
    ref_column,
)
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.iam.common import iam_resource, paginate


@register
class InstanceProfileAdapter(ResourceAdapter):
    type_id = "iam.instance-profile"
    service = "iam"
    title = "view.iam.instance-profile"
    category = "nav.iam"
    scope = Scope.GLOBAL
    set_like_paths = ("Roles",)
    volatile_paths = ("Roles[].RoleLastUsed",)
    columns = (
        name_column(),
        ref_column("roles", "col.role", "roles"),
        ColumnDef("path", "col.path", "Path"),
        ColumnDef(
            "created_at", "col.created_at", "CreateDate", kind="datetime", priority=40, min_width=20
        ),
        ColumnDef("arn", "col.arn", "Arn", default=False, max_width=80),
    )
    relations = (RelationDef("roles", "iam.role", "Roles[].RoleName", reverse="instance_profiles"),)

    def fetch(self, ctx: FetchContext) -> Iterable[Resource]:
        for raw in paginate(ctx, "list_instance_profiles", "InstanceProfiles"):
            yield iam_resource(self.type_id, "InstanceProfileName", raw)
