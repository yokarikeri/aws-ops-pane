"""route53.hosted-zone (docs/specs/08-resource-catalog.md §3.4).

Route 53 allows five API requests per second and account, so nothing here runs in parallel
and the records are read for the detail screen only.
"""

from collections.abc import Collection, Iterable, Sequence
from itertools import batched
from typing import Any

from aws_ops_pane.core.adapter import (
    ColumnDef,
    DetailTable,
    FetchContext,
    ResourceAdapter,
    Scope,
    id_column,
    name_column,
    tags_column,
)
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.registry import register
from aws_ops_pane.core.timefmt import now_utc
from aws_ops_pane.resources.route53.tagging import RESOURCE_TYPE, HostedZoneTagsMutator

MAX_RECORDS = 1000
"""Records to read for the detail screen. A zone can hold 10,000 and more."""
_TAG_BATCH = 10
"""Zones that one ListTagsForResources call accepts."""


def _zone_id(raw: dict[str, Any]) -> str:
    return str(raw["Id"]).removeprefix("/hostedzone/")


def _domain(name: str) -> str:
    """Without the final dot, and with the asterisk that the API returns as an octal code."""
    return name.removesuffix(".").replace("\\052", "*")


def _routing(record: dict[str, Any]) -> str:
    """``weight 10 (blue)``. Empty for simple routing."""
    if "SetIdentifier" not in record:
        return ""
    location = record.get("GeoLocation") or {}
    if "Weight" in record:
        text = f"weight {record['Weight']}"
    elif "Region" in record:
        text = f"latency {record['Region']}"
    elif "Failover" in record:
        text = f"failover {record['Failover']}"
    elif location:
        text = f"geolocation {'/'.join(str(part) for part in location.values())}"
    elif "GeoProximityLocation" in record:
        text = "geoproximity"
    elif "CidrRoutingConfig" in record:
        text = "cidr"
    else:
        text = "multivalue"
    return f"{text} ({record['SetIdentifier']})"


def _value(record: dict[str, Any]) -> str:
    if alias := record.get("AliasTarget"):
        return f"alias: {_domain(str(alias['DNSName']))}"
    return ", ".join(str(item["Value"]) for item in record.get("ResourceRecords") or [])


def _row(record: dict[str, Any]) -> tuple[str, ...]:
    return (
        _domain(str(record["Name"])),
        str(record["Type"]),
        _routing(record),
        str(record.get("TTL", "")),
        _value(record),
    )


def _vpcs(res: Resource, graph: ResourceGraph) -> list[str]:
    """A zone may be associated with VPCs of any region: name the region, too."""
    return [
        f"{graph.display_name(ResourceKey('ec2.vpc', str(vpc['VPCId'])))} ({vpc['VPCRegion']})"
        for vpc in res.extra["VPCs"]
    ]


def _records_shown(res: Resource, _graph: ResourceGraph) -> str | None:
    """Only if some are missing from the table."""
    shown, total = len(res.extra["Records"]), int(res.raw.get("ResourceRecordSetCount") or 0)
    return t("detail.records_shown", shown=shown, total=total) if shown < total else None


_LAZY_FIELDS = (
    ColumnDef("name_servers", "col.name_servers", lambda res, _graph: res.extra["NameServers"]),
    ColumnDef("vpcs", "col.vpc", _vpcs),
)
_RECORDS_SHOWN = ColumnDef("records_shown", "col.records_shown", _records_shown)


@register
class HostedZoneAdapter(ResourceAdapter):
    type_id = "route53.hosted-zone"
    service = "route53"
    title = "view.route53.hosted-zone"
    category = "nav.network"
    scope = Scope.GLOBAL
    lazy = True
    mutator = HostedZoneTagsMutator()
    volatile_paths = ("ResourceRecordSetCount",)
    columns = (
        name_column(),
        id_column("col.hosted_zone_id", max_width=32),
        ColumnDef("private", "col.private", "Config.PrivateZone", kind="bool", max_width=12),
        ColumnDef(
            "record_count",
            "col.record_count",
            "ResourceRecordSetCount",
            kind="number",
            min_width=4,
            max_width=8,
        ),
        ColumnDef("comment", "col.comment", "Config.Comment", priority=40, min_width=12),
        ColumnDef("managed_by", "col.managed_by", "LinkedService.ServicePrincipal", default=False),
        tags_column(),
    )

    def fetch(self, ctx: FetchContext) -> Iterable[Resource]:
        paginator = ctx.client("route53").get_paginator("list_hosted_zones")
        found = [raw for page in paginator.paginate() for raw in page["HostedZones"]]
        return self._with_tags(ctx, found)

    def fetch_ids(self, ctx: FetchContext, ids: Collection[str]) -> Iterable[Resource]:
        client = ctx.client("route53")
        found = []
        for zone_id in sorted(ids):
            try:
                found.append(client.get_hosted_zone(Id=zone_id)["HostedZone"])
            except client.exceptions.NoSuchHostedZone:
                continue
        return self._with_tags(ctx, found)

    def _with_tags(self, ctx: FetchContext, found: Sequence[dict[str, Any]]) -> Iterable[Resource]:
        client = ctx.client("route53")
        for batch in batched(found, _TAG_BATCH, strict=False):
            response = client.list_tags_for_resources(
                ResourceType=RESOURCE_TYPE, ResourceIds=[_zone_id(raw) for raw in batch]
            )
            tags = {
                str(item["ResourceId"]): {
                    str(tag["Key"]): str(tag.get("Value", "")) for tag in item["Tags"]
                }
                for item in response["ResourceTagSets"]
            }
            for raw in batch:
                zone_id = _zone_id(raw)
                yield Resource(
                    key=ResourceKey(self.type_id, zone_id),
                    raw=raw,
                    name=_domain(str(raw["Name"])),
                    arn=f"arn:{ctx.partition}:route53:::hostedzone/{zone_id}",
                    tags=tags.get(zone_id, {}),
                    fetched_at=now_utc(),
                )

    def enrich(self, ctx: FetchContext, res: Resource) -> dict[str, Any]:
        client = ctx.client("route53")
        zone = client.get_hosted_zone(Id=res.key.id)
        pages = client.get_paginator("list_resource_record_sets").paginate(
            HostedZoneId=res.key.id, PaginationConfig={"MaxItems": MAX_RECORDS}
        )
        return {
            "NameServers": (zone.get("DelegationSet") or {}).get("NameServers") or [],
            "VPCs": zone.get("VPCs") or [],
            "Records": [record for page in pages for record in page["ResourceRecordSets"]],
        }

    def detail_fields(self, res: Resource) -> Sequence[ColumnDef]:
        if not res.extra:
            return self.columns
        partial = len(res.extra["Records"]) < int(res.raw.get("ResourceRecordSetCount") or 0)
        return (*self.columns, *_LAZY_FIELDS, *((_RECORDS_SHOWN,) if partial else ()))

    def detail_tables(self, res: Resource, graph: ResourceGraph) -> Sequence[DetailTable]:
        if not res.extra:
            return ()
        headers = ("col.name", "col.type", "col.routing", "col.ttl", "col.value")
        rows = tuple(_row(record) for record in res.extra["Records"])
        return (DetailTable("detail.records", headers, rows),)
