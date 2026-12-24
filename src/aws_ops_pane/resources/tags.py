"""Editing tags, shared by every type that has them (CAT-05)."""

from abc import abstractmethod
from collections.abc import Mapping, Sequence
from typing import Annotated

from pydantic import AfterValidator

from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.mutator import Mutator, Operation, Plan, Spec, SpecField

MAX_TAGS = 50
_MAX_KEY = 128
_MAX_VALUE = 256
_MANAGED = "aws:"


def _check(tags: dict[str, str]) -> dict[str, str]:
    for key, value in tags.items():
        if key.lower().startswith(_MANAGED):
            raise ValueError(t("mutation.tags.managed", key=key))
        if not 1 <= len(key) <= _MAX_KEY:
            raise ValueError(t("mutation.tags.key_length", key=key, max=_MAX_KEY))
        if len(value) > _MAX_VALUE:
            raise ValueError(t("mutation.tags.value_length", key=key, max=_MAX_VALUE))
    if len(tags) > MAX_TAGS:
        raise ValueError(t("mutation.tags.count", max=MAX_TAGS))
    return dict(sorted(tags.items()))


class TagsSpec(Spec):
    tags: Annotated[dict[str, str], SpecField("spec.tags"), AfterValidator(_check)]


def user_tags(res: Resource) -> dict[str, str]:
    return {key: value for key, value in res.tags.items() if not key.startswith(_MANAGED)}


def managed_tags_note(res: Resource) -> list[str]:
    managed = sorted(item for item in res.tags.items() if item[0].startswith(_MANAGED))
    if not managed:
        return []
    return [t("spec.tags.managed"), *(f"  {key}: {value}" for key, value in managed)]


class TagsMutator[S: TagsSpec](Mutator[S]):
    """Plans the tag changes. Subclasses name the API, and may add more to the spec."""

    @abstractmethod
    def set_tags(self, res: Resource, tags: Mapping[str, str], summary: str) -> Operation: ...

    @abstractmethod
    def remove_tags(self, res: Resource, keys: Sequence[str], summary: str) -> Operation: ...

    def notes(self, res: Resource) -> Mapping[str, Sequence[str]]:
        return {"tags": managed_tags_note(res)}

    def tag_operations(self, res: Resource, old: S, new: S) -> list[Operation]:
        changed = {key: value for key, value in new.tags.items() if old.tags.get(key) != value}
        removed = [key for key in old.tags if key not in new.tags]
        operations = []
        if changed:
            text = ", ".join(f"{key}={value}" for key, value in changed.items())
            operations.append(self.set_tags(res, changed, t("mutation.tags.set", tags=text)))
        if removed:
            text = t("mutation.tags.remove", tags=", ".join(removed))
            operations.append(self.remove_tags(res, removed, text))
        if len(old.tags.keys() | new.tags.keys()) > MAX_TAGS:
            operations.reverse()  # make room first
        return operations

    def plan(self, action: str, current: Resource, old: S, new: S) -> Plan:
        return Plan(tuple(self.tag_operations(current, old, new)))


def tag_list(tags: Mapping[str, str]) -> list[dict[str, str]]:
    return [{"Key": key, "Value": value} for key, value in tags.items()]


class OnlyTagsMutator(TagsMutator[TagsSpec]):
    """For the types whose tags are all that can be edited."""

    spec_model = TagsSpec

    def to_spec(self, res: Resource, graph: ResourceGraph) -> TagsSpec:
        return TagsSpec(tags=user_tags(res))
