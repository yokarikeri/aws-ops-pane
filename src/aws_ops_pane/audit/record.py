"""The change record, ``change.yaml`` (docs/specs/05-audit.md §3.2)."""

import secrets
from datetime import UTC, datetime
from enum import StrEnum
from io import StringIO
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from aws_ops_pane.core.errors import AuditError
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import ResourceKey

SCHEMA: Literal["aws-ops-pane.change/v1"] = "aws-ops-pane.change/v1"


class ChangeStatus(StrEnum):
    PENDING = "pending"
    SUCCESS = "success"
    FAILED = "failed"
    PARTIAL = "partial"
    INTERRUPTED = "interrupted"


class OperationResult(StrEnum):
    NOT_RUN = "not-run"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    UNKNOWN = "unknown"
    """The app stopped during the call; it may or may not have reached AWS."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class ChangeContext(_Model):
    profile: str
    account_id: str
    region: str
    caller_arn: str


class OperationRecord(_Model):
    index: int
    service: str
    api: str
    params: dict[str, Any]
    precheck: str
    result: OperationResult = OperationResult.NOT_RUN
    request_id: str | None = None
    error: str | None = None


class ChangeRecord(_Model):
    schema_: Literal["aws-ops-pane.change/v1"] = Field(default=SCHEMA, alias="schema")
    change_id: str
    status: ChangeStatus = ChangeStatus.PENDING
    after: Literal["captured", "unavailable"] | None = None
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    tool_version: str
    context: ChangeContext
    kind: str
    action: str
    target: str
    """The id. Empty until the resource has been created."""
    target_name: str | None = None
    scope: list[str]
    """``<type_id>/<id>`` of every resource in the snapshots."""
    operations: list[OperationRecord]

    @property
    def scope_keys(self) -> list[ResourceKey]:
        return [ResourceKey(*item.split("/", 1)) for item in self.scope]

    def outcome(self) -> ChangeStatus:
        """What the results of the operations add up to."""
        results = [operation.result for operation in self.operations]
        if all(result is OperationResult.SUCCESS for result in results):
            return ChangeStatus.SUCCESS
        if OperationResult.SUCCESS in results:
            return ChangeStatus.PARTIAL
        return ChangeStatus.FAILED


def new_change_id(now: datetime) -> str:
    return f"{now.astimezone(UTC):%Y%m%dT%H%M%SZ}-{secrets.token_hex(2)}"


def dump_record(record: ChangeRecord) -> str:
    yaml = YAML(typ="safe", pure=True)
    yaml.default_flow_style = False
    yaml.sort_base_mapping_type_on_output = False  # type: ignore[assignment]
    yaml.allow_unicode = True
    stream = StringIO()
    yaml.dump(record.model_dump(mode="json", by_alias=True), stream)
    return stream.getvalue()


def parse_record(text: str, source: str) -> ChangeRecord:
    try:
        return ChangeRecord.model_validate(YAML(typ="safe", pure=True).load(text))
    except (YAMLError, ValidationError) as exc:
        raise AuditError(t("audit.bad_record", path=source, message=str(exc))) from exc
