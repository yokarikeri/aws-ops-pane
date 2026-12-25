"""Per-type change definitions: spec, validation, plan (docs/specs/04-mutation.md §3.2)."""

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, ClassVar, Literal, get_args, get_origin

import jmespath
from pydantic import BaseModel, ConfigDict, model_validator

from aws_ops_pane.core.model import Resource, ResourceKey

if TYPE_CHECKING:
    from aws_ops_pane.core.graph import ResourceGraph

CREATED = "<created>"
"""Stands for the id of the resource that an earlier operation of the plan creates."""

CREATE = "create"
UPDATE = "update"
DELETE = "delete"

type Path = tuple[str | int, ...]
"""Where something is in a spec, for example ``("ingress", 0, "ports")``."""


@dataclass(frozen=True, slots=True)
class SpecField:
    """How a field of a spec appears in the change document. Goes into ``Annotated``."""

    comment: str
    """i18n key of the explanation."""
    read_only: bool = False
    """Cannot be changed once the resource exists. Creating one asks for it."""
    item_key: tuple[str, ...] = ()
    """For a list whose items stand on their own: the fields that tell them apart."""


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
        empty: dict[str, Any] = {}
        for name, info in cls.model_fields.items():
            # The first member of ``tuple[X, ...] | None`` decides.
            kinds = [get_origin(kind) for kind in (info.annotation, *get_args(info.annotation)[:1])]
            if data.get(name) == "":
                if dict in kinds[:1]:
                    empty[name] = {}
                elif list in kinds or tuple in kinds:
                    empty[name] = []
        return {**data, **empty}

    @classmethod
    def mapping_fields(cls) -> frozenset[str]:
        """The fields whose entries stand on their own, such as tags."""
        fields = cls.model_fields.items()
        return frozenset(name for name, info in fields if get_origin(info.annotation) is dict)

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
    creates: str = ""
    """JMESPath of the id in the response, if the call creates the resource."""

    @property
    def needs_id(self) -> bool:
        """Whether it can only run once the resource has been created."""
        return _contains(self.params)

    def with_id(self, created: str) -> Operation:
        return replace(self, params=_replaced(self.params, created))

    def created_id(self, response: Mapping[str, Any]) -> str | None:
        found = jmespath.search(self.creates, response) if self.creates else None
        return str(found) if found else None


def _contains(value: Any) -> bool:
    if isinstance(value, Mapping):
        return any(_contains(item) for item in value.values())
    if isinstance(value, list | tuple):
        return any(_contains(item) for item in value)
    return bool(value == CREATED)


def _replaced(value: Any, created: str) -> Any:
    if isinstance(value, Mapping):
        return {key: _replaced(item, created) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_replaced(item, created) for item in value]
    return created if value == CREATED else value


@dataclass(frozen=True, slots=True)
class Plan:
    operations: tuple[Operation, ...] = field(default=())


class Mutator[S: Spec](ABC):
    """Write-side definition of a resource type. Stateless. Never calls AWS itself."""

    spec_model: ClassVar[type[Spec]]
    actions: ClassVar[frozenset[str]] = frozenset({UPDATE})
    """``create``, ``update``, ``delete``, and names of its own such as ``start``."""

    @abstractmethod
    def to_spec(self, res: Resource, graph: ResourceGraph) -> S:
        """The present state as a spec."""

    def notes(self, res: Resource) -> Mapping[str, Sequence[str]]:
        """More comment lines for a field: what is there but cannot be edited."""
        return {}

    def resolve(self, current: Resource | None, new: S, graph: ResourceGraph) -> S:
        """Fill in what the user may leave out and unify different spellings."""
        return new

    def validate(self, old: S, new: S, graph: ResourceGraph) -> Sequence[Issue]:
        """Checks that need more than the document itself."""
        return ()

    def check(self, action: str, current: Resource, graph: ResourceGraph) -> Sequence[Issue]:
        """``validate`` for the actions without a document to edit, such as ``delete``."""
        return ()

    def blank(self, near: Resource | None, graph: ResourceGraph) -> S:
        """What the document for a new resource starts with. ``near`` is the selected one."""
        raise NotImplementedError

    def new_name(self, new: S) -> str:
        """What to call a resource that does not exist yet."""
        raise NotImplementedError

    def plan_create(self, new: S) -> Plan:
        """The first call names the id with ``creates``; the others use ``CREATED``."""
        raise NotImplementedError

    @abstractmethod
    def plan(self, action: str, current: Resource, old: S, new: S) -> Plan:
        """The calls that turn ``old`` into ``new``, in an order that is safe to stop in."""

    def reached(self, desired: S, actual: S) -> bool:
        """Whether a read shows the change. AWS may have filled something in."""
        return actual == desired

    def acted(self, action: str, res: Resource) -> bool:
        """``reached`` for the actions of its own."""
        return True

    def scope(self, current: Resource, plan: Plan) -> Sequence[ResourceKey]:
        """The resources to record before and after."""
        return (current.key,)
