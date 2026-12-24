"""A fake ``Services`` so screens can be driven without AWS."""

from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from textual.widgets import Static

from aws_ops_pane.aws import context as aws_context
from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.context import AwsContext, LoginCommand, ProfileInfo, ProfileKind
from aws_ops_pane.aws.fetcher import StatusCallback
from aws_ops_pane.config.settings import AuditSettings, Settings
from aws_ops_pane.config.startup import Startup
from aws_ops_pane.config.state import AppState
from aws_ops_pane.core.errors import AppError, AuthExpiredError, CredentialsError
from aws_ops_pane.core.graph import LoadState, LoadStatus, ResourceGraph
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.registry import AdapterRegistry
from aws_ops_pane.mutation.service import ChangeService
from aws_ops_pane.tui.app import OpsPaneApp
from aws_ops_pane.tui.services import Connection
from tests.helpers import network_graph, network_registry

DEFAULT_PROFILES = (
    ProfileInfo(
        "dev",
        ProfileKind.SSO,
        sso_session="main",
        account_id="123456789012",
        role_name="Admin",
        region="ap-northeast-1",
    ),
    ProfileInfo("static-no-region", ProfileKind.OTHER),
)


class FakeServices:
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        registry: AdapterRegistry | None = None,
        graph_factory: Callable[[AdapterRegistry], ResourceGraph] = network_graph,
        profiles: tuple[ProfileInfo, ...] = DEFAULT_PROFILES,
    ) -> None:
        self._settings = settings or Settings()
        self._registry = registry or network_registry()
        self.graph_factory = graph_factory
        self.profiles = profiles
        self.expired = False
        self.load_error: AppError | None = None
        self.login_exit_code = 0
        self.connects: list[tuple[str, str, bool]] = []
        self.loads = 0
        self.enriched: list[str] = []
        self.enrich_error: AppError | None = None
        self.previous: list[ResourceGraph | None] = []
        self.logins: list[LoginCommand] = []
        self.state = AppState()
        self.copied: list[str] = []
        self.copy_command: str | None = "fake-copy"
        self.copy_error: AppError | None = None

    @property
    def settings(self) -> Settings:
        return self._settings

    @property
    def registry(self) -> AdapterRegistry:
        return self._registry

    def list_profiles(self) -> list[ProfileInfo]:
        return list(self.profiles)

    def find_profile(self, name: str) -> ProfileInfo:
        for profile in self.profiles:
            if profile.name == name:
                return profile
        raise CredentialsError(f"profile not found: {name}")

    def list_regions(self, profile: ProfileInfo) -> list[str]:
        return ["ap-northeast-1", "us-east-1", "eu-west-1"]

    def connect(self, profile: ProfileInfo, region: str, *, read_only: bool) -> Connection:
        if self.expired:
            raise AuthExpiredError("token expired")
        self.connects.append((profile.name, region, read_only))
        account_id = "123456789012"
        return Connection(
            AwsContext(
                profile=profile.name,
                region=region,
                account_id=account_id,
                caller_arn=f"arn:aws:sts::{account_id}:assumed-role/Admin/alice",
                account_name=self._settings.account_name(account_id),
                read_only=read_only,
            )
        )

    def load(
        self,
        connection: Connection,
        on_status: StatusCallback,
        is_cancelled: Callable[[], bool],
        previous: ResourceGraph | None = None,
    ) -> ResourceGraph:
        self.loads += 1
        self.previous.append(previous)
        if self.load_error is not None:
            raise self.load_error
        graph = self.graph_factory(self._registry)
        for adapter in self._registry.all():
            on_status(adapter.type_id, LoadStatus(LoadState.LOADING))
            on_status(adapter.type_id, graph.status(adapter.type_id))
        return graph

    def enrich(self, connection: Connection, res: Resource) -> dict[str, Any]:
        self.enriched.append(res.key.id)
        if self.enrich_error is not None:
            raise self.enrich_error
        return {"Note": f"details of {res.key.id}"}

    def changes(self, connection: Connection) -> ChangeService:
        """Enough to find that nothing was interrupted. Changes are tested with moto."""
        return ChangeService(
            self._registry,
            cast(ClientFactory, None),
            connection.context,
            Settings(audit=AuditSettings(enabled=False)),
            audit_dir=Path("unused"),
            drafts_dir=Path("unused"),
            environ={},
        )

    def login_command(self, profile: ProfileInfo) -> LoginCommand | None:
        return aws_context.login_command(profile, self._settings)

    def run_login(self, command: LoginCommand) -> int:
        self.logins.append(command)
        if self.login_exit_code == 0:
            self.expired = False
        return self.login_exit_code

    def copy_text(self, text: str) -> str | None:
        if self.copy_error is not None:
            raise self.copy_error
        self.copied.append(text)
        return self.copy_command

    def load_state(self) -> AppState:
        return self.state.model_copy(deep=True)

    def save_state(self, state: AppState) -> None:
        self.state = state


def make_app(
    services: FakeServices,
    *,
    profile: str | None = "dev",
    region: str | None = "ap-northeast-1",
    read_only: bool = False,
) -> OpsPaneApp:
    return OpsPaneApp(
        services, Startup(profile, region, language="en", timezone="UTC", read_only=read_only)
    )


def text_of(widget: Static) -> str:
    """The plain text a Static currently shows."""
    return str(widget.render())
