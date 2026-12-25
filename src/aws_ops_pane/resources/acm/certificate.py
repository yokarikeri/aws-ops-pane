"""acm.certificate (docs/specs/08-resource-catalog.md §3.2)."""

from collections.abc import Collection, Iterable, Sequence
from typing import Any

from aws_ops_pane.core.adapter import (
    ColumnDef,
    DetailTable,
    FetchContext,
    ResourceAdapter,
    name_column,
)
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.registry import register
from aws_ops_pane.core.timefmt import now_utc
from aws_ops_pane.resources.acm.tagging import CertificateTagsMutator

_KEY_TYPES = (
    "RSA_1024",
    "RSA_2048",
    "RSA_3072",
    "RSA_4096",
    "EC_prime256v1",
    "EC_secp384r1",
    "EC_secp521r1",
)
"""Unless asked for, ACM leaves out everything but the first two."""


def _tags(ctx: FetchContext, arn: str) -> dict[str, str]:
    response = ctx.client("acm").list_tags_for_certificate(CertificateArn=arn)
    return {str(tag["Key"]): str(tag.get("Value", "")) for tag in response["Tags"]}


def _extra(key: str, field: str) -> ColumnDef:
    """A detail field taken from the DescribeCertificate response."""
    return ColumnDef(
        key, f"col.{key}", lambda res, _graph: res.extra["Certificate"].get(field), max_width=80
    )


_LAZY_FIELDS = (
    _extra("all_domains", "SubjectAlternativeNames"),
    _extra("issuer", "Issuer"),
    _extra("in_use_by", "InUseBy"),
    _extra("failure", "FailureReason"),
    ColumnDef(
        "tags",
        "col.tags",
        lambda res, _graph: [f"{key}={value}" for key, value in sorted(res.extra["Tags"].items())],
    ),
)


@register
class CertificateAdapter(ResourceAdapter):
    """Tags take one call per certificate, so the list goes without them, like IAM roles."""

    type_id = "acm.certificate"
    service = "acm"
    title = "view.acm.certificate"
    category = "nav.load_balancing"
    lazy = True
    mutator = CertificateTagsMutator()
    set_like_paths = ("ExtendedKeyUsages", "KeyUsages", "SubjectAlternativeNameSummaries")
    volatile_paths = ("InUse",)
    columns = (
        name_column(),
        ColumnDef("status", "col.status", "Status", kind="state", priority=80, max_width=20),
        ColumnDef("type", "col.kind", "Type", min_width=8, max_width=13),
        ColumnDef("in_use", "col.in_use", "InUse", kind="bool", priority=60, max_width=8),
        ColumnDef(
            "expires_at", "col.expires_at", "NotAfter", kind="datetime", priority=75, min_width=20
        ),
        ColumnDef("key_algorithm", "col.key_algorithm", "KeyAlgorithm", max_width=13),
        ColumnDef(
            "domains",
            "col.domains",
            "SubjectAlternativeNameSummaries",
            default=False,
            max_width=60,
        ),
        ColumnDef("renewal", "col.renewal", "RenewalEligibility", default=False),
        ColumnDef("created_at", "col.created_at", "CreatedAt", kind="datetime", default=False),
        ColumnDef("arn", "col.arn", "CertificateArn", default=False, max_width=80),
    )

    def fetch(self, ctx: FetchContext) -> Iterable[Resource]:
        paginator = ctx.client("acm").get_paginator("list_certificates")
        for page in paginator.paginate(Includes={"keyTypes": list(_KEY_TYPES)}):
            for raw in page["CertificateSummaryList"]:
                arn = str(raw["CertificateArn"])
                yield Resource(
                    key=ResourceKey(self.type_id, arn),
                    raw=raw,
                    name=raw.get("DomainName"),
                    arn=arn,
                    tags={},
                    fetched_at=now_utc(),
                )

    def fetch_ids(self, ctx: FetchContext, ids: Collection[str]) -> Iterable[Resource]:
        """From the list, whose fields differ from DescribeCertificate, but with the tags."""
        client = ctx.client("acm")
        for res in self.fetch(ctx):
            if res.key.id not in ids:
                continue
            try:
                res.tags = _tags(ctx, res.key.id)
            except client.exceptions.ResourceNotFoundException:
                continue  # deleted since it was listed
            yield res

    def enrich(self, ctx: FetchContext, res: Resource) -> dict[str, Any]:
        arn = res.key.id
        found = ctx.client("acm").describe_certificate(CertificateArn=arn)["Certificate"]
        return {"Certificate": found, "Tags": _tags(ctx, arn)}

    def detail_fields(self, res: Resource) -> Sequence[ColumnDef]:
        return (*self.columns, *(_LAZY_FIELDS if res.extra else ()))

    def detail_tables(self, res: Resource, graph: ResourceGraph) -> Sequence[DetailTable]:
        if not res.extra:
            return ()
        rows = []
        for item in res.extra["Certificate"].get("DomainValidationOptions") or []:
            record = item.get("ResourceRecord") or {}
            text = " ".join(
                str(record[part]) for part in ("Name", "Type", "Value") if part in record
            )
            rows.append(
                (
                    str(item["DomainName"]),
                    str(item.get("ValidationMethod") or ""),
                    str(item.get("ValidationStatus") or ""),
                    text,
                )
            )
        headers = ("col.domain", "col.method", "col.status", "col.dns_record")
        return (DetailTable("detail.domain_validation", headers, tuple(rows)),)
