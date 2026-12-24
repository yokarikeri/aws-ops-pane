"""Per-type change definitions: spec, validation, plan (docs/specs/04-mutation.md §3.2)."""

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Literal, get_origin

from pydantic import BaseModel, ConfigDict, model_validator

from aws_ops_pane.core.model import Resource, ResourceKey

if TYPE_CHECKING:
    from aws_ops_pane.core.graph import ResourceGraph

type Path = tuple[str | int, ...]
"""Where something is in a spec, for example ``("ingress", 0, "ports")``."""


@dataclass(frozen=True, slots=True)
class SpecField:
    """How a field of a spec appears in the change document. Goes into ``Annotated``."""

    comment: str
    """i18n key of the explanation."""
    read_only: bool = False


class Spec(BaseModel):
    """The desired state of a resource, as people write it.

    Every scalar arrives as text, because YAML would otherwise guess types.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="before")
    @classmethod
    def _empty_containers(cls, data: Any) -> Any:
        """``tags:`` with nothing below it is an empty mapping, not an empty text."""
        if not isinstance(data, dict):
            return data
        containers = {
            name
            for name, info in cls.model_fields.items()
            if get_origin(info.annotation) in (dict, list, tuple)
        }
        empty: dict[str, Any] = {
            name: {} if get_origin(cls.model_fields[name].annotation) is dict else []
            for name in containers
            if data.get(name) == ""
        }
        return {**data, **empty}

    @classmethod
    def field_info(cls, name: str) -> SpecField | None:
        metadata = cls.model_fields[name].metadata
        return next((item for item in metadata if isinstance(item, SpecField)), None)


@dataclass(frozen=True, slots=True)
class Issue:
    """Something ``Mutator.validate`` found."""

    severity: Literal["error", "warning"]
    message: str
    path: Path = ()


@dataclass(frozen=True, slots=True)
class Operation:
    """One AWS API call."""

    service: str
    """boto3 service name."""
    api: str
    params: Mapping[str, Any]
    summary: str
    """One translated line."""
    destructive: bool = False


@dataclass(frozen=True, slots=True)
class Plan:
    operations: tuple[Operation, ...] = field(default=())


class Mutator[S: Spec](ABC):
    """Write-side definition of a resource type. Stateless. Never calls AWS itself."""

    spec_model: ClassVar[type[Spec]]
    actions: ClassVar[frozenset[str]] = frozenset({"update"})

    @abstractmethod
    def to_spec(self, res: Resource, graph: ResourceGraph) -> S:
        """The present state as a spec."""

    def notes(self, res: Resource) -> Mapping[str, Sequence[str]]:
        """More comment lines for a field: what is there but cannot be edited."""
        return {}

    def resolve(self, current: Resource, new: S) -> S:
        """Fill in what the user may leave out and unify different spellings."""
        return new

    def validate(self, old: S, new: S, graph: ResourceGraph) -> Sequence[Issue]:
        """Checks that need more than the document itself."""
        return ()

    @abstractmethod
    def plan(self, action: str, current: Resource, old: S, new: S) -> Plan:
        """The calls that turn ``old`` into ``new``, in an order that is safe to stop in."""

    def reached(self, desired: S, actual: S) -> bool:
        """Whether a read shows the change. AWS may have filled something in."""
        return actual == desired

    def scope(self, current: Resource, plan: Plan) -> Sequence[ResourceKey]:
        """The resources to record before and after."""
        return (current.key,)
