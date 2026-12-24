"""What the UI needs from the outside world. Injected so tests can replace it."""

import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from aws_ops_pane.aws import context as aws_context
from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.context import AwsContext, LoginCommand, ProfileInfo
from aws_ops_pane.aws.fetcher import StatusCallback, enrich, load_graph
from aws_ops_pane.config import paths
from aws_ops_pane.config.settings import Settings
from aws_ops_pane.config.state import AppState, load_state, save_state
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.registry import AdapterRegistry
from aws_ops_pane.mutation.service import ChangeService
from aws_ops_pane.tui import clipboard


@dataclass(frozen=True, slots=True)
class Connection:
    """An identified context plus whatever is needed to load from it."""

    context: AwsContext
    clients: ClientFactory | None = None


class Services(Protocol):
    @property
    def settings(self) -> Settings: ...

    @property
    def registry(self) -> AdapterRegistry: ...

    def list_profiles(self) -> list[ProfileInfo]: ...

    def find_profile(self, name: str) -> ProfileInfo: ...

    def list_regions(self, profile: ProfileInfo) -> list[str]: ...

    def connect(self, profile: ProfileInfo, region: str, *, read_only: bool) -> Connection: ...

    def load(
        self,
        connection: Connection,
        on_status: StatusCallback,
        is_cancelled: Callable[[], bool],
        previous: ResourceGraph | None = None,
    ) -> ResourceGraph: ...

    def enrich(self, connection: Connection, res: Resource) -> dict[str, Any]: ...

    def changes(self, connection: Connection) -> ChangeService: ...

    def login_command(self, profile: ProfileInfo) -> LoginCommand | None: ...

    def run_login(self, command: LoginCommand) -> int: ...

    def copy_text(self, text: str) -> str | None:
        """Return the command used, or None if the terminal has to copy (OSC 52)."""
        ...

    def load_state(self) -> AppState: ...

    def save_state(self, state: AppState) -> None: ...


class AwsServices:
    """The real implementation, backed by boto3 and the user's files."""

    def __init__(
        self, settings: Settings, registry: AdapterRegistry, audit_dir: Path | None = None
    ) -> None:
        self._settings = settings
        self._audit_dir = audit_dir or settings.audit.resolved_dir()
        self._registry = registry

    @property
    def settings(self) -> Settings:
        return self._settings

    @property
    def registry(self) -> AdapterRegistry:
        return self._registry

    def list_profiles(self) -> list[ProfileInfo]:
        return aws_context.list_profiles()

    def find_profile(self, name: str) -> ProfileInfo:
        return aws_context.find_profile(name)

    def list_regions(self, profile: ProfileInfo) -> list[str]:
        return aws_context.list_regions(profile, self._settings.aws.regions)

    def connect(self, profile: ProfileInfo, region: str, *, read_only: bool) -> Connection:
        clients, context = aws_context.connect(profile, region, self._settings, read_only=read_only)
        return Connection(context, clients)

    def load(
        self,
        connection: Connection,
        on_status: StatusCallback,
        is_cancelled: Callable[[], bool],
        previous: ResourceGraph | None = None,
    ) -> ResourceGraph:
        if connection.clients is None:
            raise ValueError("connection has no clients")
        return load_graph(
            self._registry,
            connection.clients,
            connection.context,
            max_workers=self._settings.aws.max_concurrency,
            on_status=on_status,
            is_cancelled=is_cancelled,
            previous=previous,
        )

    def enrich(self, connection: Connection, res: Resource) -> dict[str, Any]:
        adapter = self._registry.get(res.key.type_id)
        if connection.clients is None or adapter is None:
            raise ValueError("nothing to load the details from")
        return enrich(adapter, connection.clients, connection.context, res)

    def changes(self, connection: Connection) -> ChangeService:
        if connection.clients is None:
            raise ValueError("connection has no clients")
        return ChangeService(
            self._registry,
            connection.clients,
            connection.context,
            self._settings,
            audit_dir=self._audit_dir,
            drafts_dir=paths.drafts_dir(),
            environ=os.environ,
        )

    def login_command(self, profile: ProfileInfo) -> LoginCommand | None:
        return aws_context.login_command(profile, self._settings)

    def run_login(self, command: LoginCommand) -> int:
        """Run the login command in the foreground. The caller suspends the TUI first."""
        try:
            completed = subprocess.run(
                list(command.argv), env={**os.environ, **command.env}, check=False
            )
        except FileNotFoundError:
            return 127
        return completed.returncode

    def copy_text(self, text: str) -> str | None:
        return clipboard.copy(text, self._settings.ui.clipboard)

    def load_state(self) -> AppState:
        return load_state(paths.state_file())

    def save_state(self, state: AppState) -> None:
        save_state(paths.state_file(), state)
