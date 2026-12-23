"""ec2.image (docs/specs/08-resource-catalog.md §3.3)."""

from collections.abc import Iterable
from itertools import batched

from aws_ops_pane.core.adapter import (
    ColumnDef,
    FetchContext,
    ResourceAdapter,
    id_column,
    name_column,
    tags_column,
)
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.ec2.common import ec2_resource, iso_datetime, paginate

_FILTER_LIMIT = 200
"""Values that one EC2 filter accepts."""


@register
class ImageAdapter(ResourceAdapter):
    """The account's own AMIs plus those its instances were launched from.

    Never ask without an owner or a filter: that returns every public AMI.
    """

    type_id = "ec2.image"
    service = "ec2"
    title = "view.ec2.image"
    category = "nav.compute"
    depends_on = ("ec2.instance",)
    columns = (
        name_column(),
        id_column("col.image_id"),
        ColumnDef("state", "col.state", "State", kind="state", priority=60, max_width=12),
        ColumnDef("architecture", "col.architecture", "Architecture", priority=40, max_width=12),
        ColumnDef(
            "created_at",
            "col.created_at",
            lambda res, _graph: iso_datetime(res.raw.get("CreationDate")),
            kind="datetime",
            priority=55,
            min_width=20,
        ),
        ColumnDef("owner", "col.owner", "ImageOwnerAlias || OwnerId", priority=50, min_width=12),
        ColumnDef("public", "col.public", "Public", kind="bool", default=False),
        ColumnDef("root_device_type", "col.root_device_type", "RootDeviceType", default=False),
        ColumnDef(
            "deprecated_at",
            "col.deprecated_at",
            lambda res, _graph: iso_datetime(res.raw.get("DeprecationTime")),
            kind="datetime",
            default=False,
        ),
        ColumnDef("description", "col.description", "Description", default=False),
        tags_column(),
    )

    def fetch(self, ctx: FetchContext) -> Iterable[Resource]:
        found: set[str] = set()
        for res in self._describe(ctx, Owners=["self"], IncludeDisabled=True):
            found.add(res.key.id)
            yield res
        used = {res.raw.get("ImageId") for res in ctx.loaded("ec2.instance")}
        missing = sorted(str(image) for image in used - found if image)
        for ids in batched(missing, _FILTER_LIMIT, strict=False):
            # A filter skips deregistered AMIs; ImageIds would fail the whole call.
            yield from self._describe(ctx, Filters=[{"Name": "image-id", "Values": list(ids)}])

    def _describe(self, ctx: FetchContext, **params: object) -> Iterable[Resource]:
        for raw in paginate(ctx, "describe_images", "Images", IncludeDeprecated=True, **params):
            res = ec2_resource(ctx, self.type_id, "ImageId", raw)
            res.name = raw.get("Name") or res.name
            yield res
