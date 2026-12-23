"""iam.role (docs/specs/08-resource-catalog.md §3.3)."""

from collections.abc import Iterable

from aws_ops_pane.core.adapter import (
    ColumnDef,
    FetchContext,
    ResourceAdapter,
    Scope,
    name_column,
)
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.iam.common import iam_resource, paginate


@register
class RoleAdapter(ResourceAdapter):
    type_id = "iam.role"
    service = "iam"
    title = "view.iam.role"
    category = "nav.iam"
    scope = Scope.GLOBAL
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
