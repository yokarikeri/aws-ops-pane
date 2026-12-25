"""Per-type read definitions: fetch, columns, relations (docs/specs/02-resource-graph.md)."""

from abc import ABC, abstractmethod
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Protocol

import jmespath
from jmespath.parser import ParsedResult

from aws_ops_pane.core.model import Resource

if TYPE_CHECKING:
    from aws_ops_pane.core.graph import ResourceGraph
    from aws_ops_pane.core.mutator import Mutator

ColumnKind = Literal["text", "number", "bool", "datetime", "state", "ref"]
Truncate = Literal["end", "middle", "start"]
ValueFn = Callable[[Resource, "ResourceGraph"], object]
ExtractFn = Callable[[Resource, "ResourceGraph"], Iterable[str]]


class Scope(StrEnum):
    REGIONAL = "regional"
    GLOBAL = "global"


@cache
def _compiled(expression: str) -> ParsedResult:
    return jmespath.compile(expression)


@dataclass(frozen=True, slots=True)
class ColumnDef:
    """One table column. ``value`` is a JMESPath over ``Resource.raw`` or a function."""

    key: str
    label: str
    """i18n key of the header."""
    value: str | ValueFn
    kind: ColumnKind = "text"
    default: bool = True
    """Shown unless the user hides it."""
    priority: int = 50
    """Columns with a lower priority shrink, then disappear, first on a narrow terminal."""
    min_width: int = 6
    max_width: int = 40
    truncate: Truncate = "end"

    def evaluate(self, res: Resource, graph: ResourceGraph) -> object:
        if callable(self.value):
            return self.value(res, graph)
        return _compiled(self.value).search(res.raw)


@dataclass(frozen=True, slots=True)
class RelationDef:
    """A forward relation; the reverse direction is derived automatically."""

    name: str
    target: str
    """type_id of the referenced resources."""
    extract: str | ExtractFn
    """JMESPath over ``Resource.raw`` yielding an id or a list of ids, or a function."""
    reverse: str
    """Name of the relation as seen from the target."""

    def target_ids(self, res: Resource, graph: ResourceGraph) -> list[str]:
        found: object
        if callable(self.extract):
            found = list(self.extract(res, graph))
        else:
            found = _compiled(self.extract).search(res.raw)
        if found is None:
            return []
        candidates = found if isinstance(found, list) else [found]
        ids: list[str] = []
        for candidate in candidates:
            if isinstance(candidate, str) and candidate and candidate not in ids:
                ids.append(candidate)
        return ids


@dataclass(frozen=True, slots=True)
class DetailTable:
    """A table on the detail overview, for things repeated inside one resource."""

    title: str
    """i18n key."""
    headers: tuple[str, ...]
    """i18n keys."""
    rows: tuple[tuple[str, ...], ...]


class FetchContext(Protocol):
    """What an adapter may use while fetching. Implemented in the ``aws`` layer."""

    @property
    def region(self) -> str: ...

    @property
    def account_id(self) -> str: ...

    @property
    def partition(self) -> str:
        """``aws``, ``aws-cn``, …: the second part of every ARN."""
        ...

    def client(self, service: str) -> Any:
        """Return the shared boto3 client for ``service``."""
        ...

    def loaded(self, type_id: str) -> Sequence[Resource]:
        """Resources of an earlier stage (only types listed in ``depends_on``)."""
        ...


class ResourceAdapter(ABC):
    """Read-side definition of one resource type. Stateless; one instance is registered."""

    type_id: ClassVar[str]
    service: ClassVar[str]
    """boto3 service name, used for clients and for naming denied actions."""
    title: ClassVar[str]
    """i18n key of the plural display name."""
    category: ClassVar[str]
    """i18n key of the sidebar group."""
    scope: ClassVar[Scope] = Scope.REGIONAL
    depends_on: ClassVar[tuple[str, ...]] = ()
    columns: ClassVar[tuple[ColumnDef, ...]]
    relations: ClassVar[tuple[RelationDef, ...]] = ()
    lazy: ClassVar[bool] = False
    """Whether ``enrich`` has more to fetch when the detail is opened (RES-09)."""
    volatile_paths: ClassVar[tuple[str, ...]] = ()
    """Parts of ``snapshot`` that change by themselves, such as ``Items[].LastUsed`` (RES-11)."""
    set_like_paths: ClassVar[tuple[str, ...]] = ()
    """Lists in ``snapshot`` whose order means nothing (RES-11)."""
    mutator: ClassVar[Mutator[Any] | None] = None
    """How to change resources of this type. None means read-only."""

    @abstractmethod
    def fetch(self, ctx: FetchContext) -> Iterable[Resource]:
        """Fetch every resource of this type in the context. Always paginate."""

    def fetch_ids(self, ctx: FetchContext, ids: Collection[str]) -> Iterable[Resource]:
        """Fetch the current state of some resources; missing ones are left out (RES-10).

        May return more detail than ``fetch``, for example the tags of an IAM role.
        """
        return [res for res in self.fetch(ctx) if res.key.id in ids]

    def snapshot(self, res: Resource) -> dict[str, Any]:
        """The state to compare and to record, before normalization (RES-11)."""
        return res.raw

    def raw_from_snapshot(self, properties: dict[str, Any]) -> dict[str, Any]:
        """The reverse of ``snapshot``, as far as the mutator of this type needs it."""
        return properties

    def enrich(self, ctx: FetchContext, res: Resource) -> dict[str, Any]:
        """Fetch the expensive details of one resource; stored in ``Resource.extra``."""
        return {}

    def detail_fields(self, res: Resource) -> Sequence[ColumnDef]:
        """Fields shown on the detail overview. Defaults to every column."""
        return self.columns

    def detail_tables(self, res: Resource, graph: ResourceGraph) -> Sequence[DetailTable]:
        """Tables shown below the fields on the detail overview."""
        return ()


# --------------------------------------------------------------------------- column helpers


def name_column() -> ColumnDef:
    return ColumnDef(
        key="name",
        label="col.name",
        value=lambda res, _graph: res.name,
        priority=100,
        min_width=20,  # rather hide a column than make the rows indistinguishable
        max_width=32,
    )


def id_column(label: str, *, max_width: int = 24) -> ColumnDef:
    return ColumnDef(
        key="id",
        label=label,
        value=lambda res, _graph: res.key.id,
        priority=90,
        min_width=12,
        max_width=max_width,
        truncate="middle",
    )


def tags_column() -> ColumnDef:
    return ColumnDef(
        key="tags",
        label="col.tags",
        value=lambda res, _graph: [f"{key}={value}" for key, value in sorted(res.tags.items())],
        default=False,
        priority=10,
        max_width=60,
    )


def ref_column(
    key: str,
    label: str,
    relation: str,
    *,
    default: bool = True,
    priority: int = 60,
    max_width: int = 28,
) -> ColumnDef:
    """A column showing the display names of the resources behind ``relation``."""

    def value(res: Resource, graph: ResourceGraph) -> object:
        names = [graph.display_name(ref.key) for ref in graph.refs(res.key).get(relation, ())]
        if not names:
            return None
        return names[0] if len(names) == 1 else names

    return ColumnDef(
        key=key,
        label=label,
        value=value,
        kind="ref",
        default=default,
        priority=priority,
        min_width=14,
        max_width=max_width,
        truncate="middle",  # names often share a prefix, ids differ at the end
    )


def count_column(
    key: str, label: str, relation: str, *, counted: str, default: bool = True
) -> ColumnDef:
    """A column counting the resources of type ``counted`` behind ``relation``.

    Empty, not zero, when that type could not be loaded: "0" would read as "unused".
    """

    def value(res: Resource, graph: ResourceGraph) -> object:
        if not graph.is_loaded(counted):
            return None
        return len(graph.refs(res.key).get(relation, ()))

    return ColumnDef(
        key=key,
        label=label,
        value=value,
        kind="number",
        default=default,
        priority=40,
        min_width=4,
        max_width=10,
    )
