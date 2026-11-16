"""boto3 session and client management (docs/specs/01-context-auth.md §3.3)."""

import threading
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError

from aws_ops_pane import __version__
from aws_ops_pane.aws.errors import map_exception


class ClientFactory:
    """One session per (profile, region); one shared client per service.

    botocore clients are thread safe once created, so fetch workers share them.
    """

    def __init__(self, profile: str | None, region: str, *, max_concurrency: int = 8) -> None:
        self.profile = profile
        self.region = region
        try:
            self._session = boto3.Session(profile_name=profile, region_name=region)
        except BotoCoreError as exc:
            raise map_exception(exc) from exc
        self._config = Config(
            retries={"mode": "standard", "total_max_attempts": 5},
            connect_timeout=5,
            read_timeout=30,
            max_pool_connections=max(max_concurrency, 10),
            user_agent_extra=f"aws-ops-pane/{__version__}",
        )
        self._clients: dict[str, Any] = {}
        self._lock = threading.Lock()

    def client(self, service: str) -> Any:
        with self._lock:
            client = self._clients.get(service)
            if client is None:
                try:
                    client = self._session.client(service, config=self._config)  # type: ignore[call-overload]
                except BotoCoreError as exc:
                    raise map_exception(exc) from exc
                self._clients[service] = client
            return client

    def static_regions(self) -> list[str]:
        """Regions known to the SDK, without calling AWS."""
        return list(self._session.get_available_regions("ec2"))
