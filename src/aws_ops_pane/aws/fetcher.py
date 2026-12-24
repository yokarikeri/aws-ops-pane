"""Staged, parallel loading of the resource graph (docs/specs/02-resource-graph.md §3.6)."""

import logging
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from typing import Any

from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.context import AwsContext
from aws_ops_pane.aws.errors import map_exception
from aws_ops_pane.core.adapter import ResourceAdapter, Scope
from aws_ops_pane.core.errors import (
    AccessDeniedError,
    AppError,
    AuthExpiredError,
    LoadCancelledError,
)
from aws_ops_pane.core.graph import LoadState, LoadStatus, ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.registry import AdapterRegistry
from aws_ops_pane.core.timefmt import now_utc

log = logging.getLogger(__name__)

StatusCallback = Callable[[str, LoadStatus], None]


class AwsFetchContext:
    """The ``FetchContext`` handed to adapters."""

    def __init__(
        self, clients: ClientFactory, context: AwsContext, loaded: dict[str, list[Resource]]
    ) -> None:
        self._clients = clients
        self._context = context
        self._loaded = loaded

    @property
    def region(self) -> str:
        return self._context.region

    @property
    def account_id(self) -> str:
        return self._context.account_id

    @property
    def partition(self) -> str:
        return self._context.caller_arn.split(":")[1]

    def client(self, service: str) -> Any:
        return self._clients.client(service)

    def loaded(self, type_id: str) -> Sequence[Resource]:
        return self._loaded.get(type_id, [])


def plan_stages(adapters: Sequence[ResourceAdapter]) -> list[list[ResourceAdapter]]:
    """Group adapters so that each stage only depends on earlier stages."""
    known = {adapter.type_id for adapter in adapters}
    for adapter in adapters:
        missing = [dep for dep in adapter.depends_on if dep not in known]
        if missing:
            raise ValueError(f"{adapter.type_id} depends on unregistered type(s): {missing}")
    remaining = list(adapters)
    done: set[str] = set()
    stages: list[list[ResourceAdapter]] = []
    while remaining:
        stage = [a for a in remaining if all(dep in done for dep in a.depends_on)]
        if not stage:
            cycle = ", ".join(a.type_id for a in remaining)
            raise ValueError(f"dependency cycle between adapters: {cycle}")
        stages.append(stage)
        done.update(a.type_id for a in stage)
        remaining = [a for a in remaining if a.type_id not in done]
    return stages


def _fetch(adapter: ResourceAdapter, ctx: AwsFetchContext) -> list[Resource]:
    try:
        return list(adapter.fetch(ctx))
    except Exception as exc:
        raise map_exception(exc, service=adapter.service) from exc


def enrich(
    adapter: ResourceAdapter, clients: ClientFactory, context: AwsContext, res: Resource
) -> dict[str, Any]:
    """Fetch the lazy details of one resource (RES-09). Raises ``AppError``."""
    try:
        return adapter.enrich(AwsFetchContext(clients, context, {}), res)
    except Exception as exc:
        raise map_exception(exc, service=adapter.service) from exc


def fetch_current(
    registry: AdapterRegistry,
    clients: ClientFactory,
    context: AwsContext,
    keys: Iterable[ResourceKey],
) -> dict[ResourceKey, Resource]:
    """The current state of ``keys``; deleted ones are left out (RES-10). Raises ``AppError``."""
    ctx = AwsFetchContext(clients, context, {})
    ids_by_type: dict[str, list[str]] = {}
    for key in dict.fromkeys(keys):
        ids_by_type.setdefault(key.type_id, []).append(key.id)
    found: dict[ResourceKey, Resource] = {}
    for type_id, ids in ids_by_type.items():
        adapter = registry.get(type_id)
        if adapter is None:
            raise ValueError(f"unknown resource type: {type_id}")
        try:
            found.update((res.key, res) for res in adapter.fetch_ids(ctx, ids))
        except Exception as exc:
            raise map_exception(exc, service=adapter.service) from exc
    return found


def load_graph(
    registry: AdapterRegistry,
    clients: ClientFactory,
    context: AwsContext,
    *,
    max_workers: int = 8,
    on_status: StatusCallback | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    previous: ResourceGraph | None = None,
) -> ResourceGraph:
    """Fetch every registered type and link the result.

    A failing type is isolated (RES-07): it gets a ``denied`` / ``error`` status and the
    others still load. An expired session aborts the whole load with ``AuthExpiredError``.
    Global types that ``previous`` (a graph of the same caller in another region) already
    holds are taken from it instead of being fetched again.
    """
    graph = ResourceGraph()
    loaded: dict[str, list[Resource]] = {}
    ctx = AwsFetchContext(clients, context, loaded)

    def publish(type_id: str, status: LoadStatus) -> None:
        graph.set_status(type_id, status)
        if on_status is not None:
            on_status(type_id, status)

    def check_cancelled() -> None:
        if is_cancelled is not None and is_cancelled():
            raise LoadCancelledError("load cancelled")

    stages = plan_stages(registry.all())
    with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="fetch") as pool:
        for stage in stages:
            check_cancelled()
            futures: dict[Future[list[Resource]], ResourceAdapter] = {}
            for adapter in stage:
                if (
                    previous is not None
                    and adapter.scope is Scope.GLOBAL
                    and previous.is_loaded(adapter.type_id)
                ):
                    kept = list(previous.resources(adapter.type_id))
                    loaded[adapter.type_id] = kept
                    graph.add(adapter.type_id, kept)
                    publish(adapter.type_id, previous.status(adapter.type_id))
                    continue
                failed = next(
                    (dep for dep in adapter.depends_on if graph.status(dep).state != LoadState.OK),
                    None,
                )
                if failed is not None:
                    message = t("status.dependency_failed", type=failed)
                    publish(adapter.type_id, LoadStatus(LoadState.ERROR, message))
                    continue
                publish(adapter.type_id, LoadStatus(LoadState.LOADING))
                futures[pool.submit(_fetch, adapter, ctx)] = adapter

            expired: AuthExpiredError | None = None
            for future in as_completed(futures):
                adapter = futures[future]
                try:
                    resources = future.result()
                except AuthExpiredError as exc:
                    expired = exc
                    publish(adapter.type_id, LoadStatus(LoadState.ERROR, str(exc)))
                except AccessDeniedError as exc:
                    log.info("access denied for %s (%s)", adapter.type_id, exc.action)
                    publish(
                        adapter.type_id,
                        LoadStatus(LoadState.DENIED, t("status.denied", action=exc.action)),
                    )
                except AppError as exc:
                    log.warning("failed to load %s: %s", adapter.type_id, exc)
                    publish(
                        adapter.type_id,
                        LoadStatus(LoadState.ERROR, t("status.error", message=str(exc))),
                    )
                else:
                    loaded[adapter.type_id] = resources
                    graph.add(adapter.type_id, resources)
                    publish(
                        adapter.type_id,
                        LoadStatus(LoadState.OK, count=len(resources), fetched_at=now_utc()),
                    )
            if expired is not None:
                raise expired
    check_cancelled()
    graph.link(registry.relations_for)
    return graph
