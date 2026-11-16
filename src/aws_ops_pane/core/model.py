"""The common resource model (docs/specs/02-resource-graph.md)."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(frozen=True, slots=True, order=True)
class ResourceKey:
    """Identifies a resource within one context (account x region)."""

    type_id: str
    id: str

    def __str__(self) -> str:
        return f"{self.type_id}/{self.id}"


@dataclass(slots=True)
class Resource:
    key: ResourceKey
    raw: dict[str, Any]
    """One element of the describe/list response, unmodified."""
    name: str | None
    arn: str | None
    tags: dict[str, str]
    fetched_at: datetime
    extra: dict[str, Any] = field(default_factory=dict)
    """Details fetched lazily (RES-09)."""

    @property
    def label(self) -> str:
        """Human-facing identification: the name if there is one, else the id."""
        return self.name or self.key.id


@dataclass(frozen=True, slots=True)
class Ref:
    """A reference from one resource to another under a relation name."""

    relation: str
    key: ResourceKey
    resolved: bool
    """False when the target is not in the graph (other account, unsupported type, deleted)."""
