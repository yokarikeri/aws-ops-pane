"""Builders and a real Git repository for the audit tests."""

import subprocess
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aws_ops_pane.audit.record import ChangeContext, ChangeRecord, OperationRecord
from aws_ops_pane.audit.recorder import Recorder
from aws_ops_pane.core.adapter import Scope
from aws_ops_pane.core.errors import AppError
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.registry import AdapterRegistry
from tests.helpers import fake_adapter, make_resource

THING = ResourceKey("t.thing", "x-1")
ROLE = ResourceKey("t.role", "admin")
STARTED = datetime(2026, 11, 16, 2, 15, tzinfo=UTC)


def git(directory: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(directory), *args], capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def registry() -> AdapterRegistry:
    found = AdapterRegistry()
    found.register(fake_adapter("t.thing"))
    role = fake_adapter("t.role")
    role.scope = Scope.GLOBAL
    found.register(role)
    return found


class Cloud:
    """The present state of the resources, as a test changes it."""

    def __init__(self) -> None:
        self.state: dict[ResourceKey, dict[str, Any]] = {THING: {"Size": 1}}
        self.error: AppError | None = None

    def fetch(self, keys: Iterable[ResourceKey]) -> dict[ResourceKey, Resource]:
        if self.error is not None:
            raise self.error
        return {
            key: make_resource(key.type_id, key.id, self.state[key])
            for key in keys
            if key in self.state
        }


def recorder(directory: Path, cloud: Cloud, *, enabled: bool = True) -> Recorder:
    return Recorder(directory, registry(), cloud.fetch, enabled=enabled)


def change(
    *scope: ResourceKey, change_id: str = "20261116T021500Z-7f3a", apis: tuple[str, ...] = ("Set",)
) -> ChangeRecord:
    keys = scope or (THING,)
    return ChangeRecord(
        change_id=change_id,
        started_at=STARTED,
        tool_version="0.1.0",
        context=ChangeContext(
            profile="dev-admin",
            account_id="123456789012",
            region="ap-northeast-1",
            caller_arn="arn:aws:sts::123456789012:assumed-role/Admin/alice",
        ),
        kind=keys[0].type_id,
        action="update",
        target=keys[0].id,
        target_name="web",
        scope=[str(key) for key in keys],
        operations=[
            OperationRecord(
                index=index, service="ec2", api=api, params={"Id": "x-1"}, precheck="params-ok"
            )
            for index, api in enumerate(apis, start=1)
        ],
    )
