"""ec2.launch-template (docs/specs/08-resource-catalog.md §3.3)."""

from collections.abc import Sequence
from typing import Any

from aws_ops_pane.core.adapter import (
    ColumnDef,
    DetailTable,
    FetchContext,
    id_column,
    name_column,
    tags_column,
)
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.ec2.common import Ec2AdapterById, paginate


def _without_user_data(version: dict[str, Any]) -> dict[str, Any]:
    """User data often holds secrets: keep only whether there is any (CAT-07)."""
    data = dict(version.get("LaunchTemplateData") or {})
    has_user_data = bool(data.pop("UserData", None))
    return {**version, "LaunchTemplateData": data, "HasUserData": has_user_data}


def _security_groups(data: dict[str, Any], graph: ResourceGraph) -> str:
    ids = [
        *(data.get("SecurityGroupIds") or []),
        *(
            group
            for interface in data.get("NetworkInterfaces") or []
            for group in interface.get("Groups") or []
        ),
    ]
    names = [graph.display_name(ResourceKey("ec2.security-group", str(item))) for item in ids]
    return ", ".join(dict.fromkeys((*names, *(data.get("SecurityGroups") or []))))


def _row(version: dict[str, Any], graph: ResourceGraph) -> tuple[str, ...]:
    data = version["LaunchTemplateData"]
    profile = data.get("IamInstanceProfile") or {}
    return (
        str(version["VersionNumber"]),
        str(data.get("ImageId") or ""),
        str(data.get("InstanceType") or ""),
        str(data.get("KeyName") or ""),
        _security_groups(data, graph),
        str(profile.get("Name") or profile.get("Arn", "").rpartition("/")[2]),
        t("value.yes") if version["HasUserData"] else t("value.no"),
        str(version.get("VersionDescription") or ""),
    )


@register
class LaunchTemplateAdapter(Ec2AdapterById):
    """The contents of a version are read for the detail screen only, never for a record."""

    type_id = "ec2.launch-template"
    operation = "describe_launch_templates"
    result_key = "LaunchTemplates"
    id_field = "LaunchTemplateId"
    id_param = "LaunchTemplateIds"
    title = "view.ec2.launch-template"
    category = "nav.compute"
    lazy = True
    columns = (
        name_column(),
        id_column("col.launch_template_id"),
        ColumnDef(
            "default_version",
            "col.default_version",
            "DefaultVersionNumber",
            kind="number",
            priority=60,
            max_width=8,
        ),
        ColumnDef(
            "latest_version",
            "col.latest_version",
            "LatestVersionNumber",
            kind="number",
            priority=60,
            max_width=8,
        ),
        ColumnDef(
            "created_at", "col.created_at", "CreateTime", kind="datetime", priority=40, min_width=20
        ),
        ColumnDef("created_by", "col.created_by", "CreatedBy", default=False, max_width=80),
        tags_column(),
    )

    def display_name(self, raw: dict[str, Any], tagged: str | None) -> str | None:
        return raw.get("LaunchTemplateName") or tagged

    def enrich(self, ctx: FetchContext, res: Resource) -> dict[str, Any]:
        found = paginate(
            ctx,
            "describe_launch_template_versions",
            "LaunchTemplateVersions",
            LaunchTemplateId=res.key.id,
            Versions=["$Default", "$Latest"],
        )
        # Often one and the same version.
        versions = {version["VersionNumber"]: _without_user_data(version) for version in found}
        return {"Versions": [versions[number] for number in sorted(versions)]}

    def detail_tables(self, res: Resource, graph: ResourceGraph) -> Sequence[DetailTable]:
        if not res.extra:
            return ()
        headers = (
            "col.version",
            "col.image",
            "col.type",
            "col.key_pair",
            "col.security_groups",
            "col.instance_profile",
            "col.user_data",
            "col.description",
        )
        rows = tuple(_row(version, graph) for version in res.extra["Versions"])
        return (DetailTable("detail.template_versions", headers, rows),)
