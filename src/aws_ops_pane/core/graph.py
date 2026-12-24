"""In-memory resource graph with bidirectional relations (docs/specs/02-resource-graph.md)."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from aws_ops_pane.core.adapter import RelationDef
from aws_ops_pane.core.model import Ref, Resource, ResourceKey


class LoadState(StrEnum):
    PENDING = "pending"
    LOADING = "loading"
    OK = "ok"
    DENIED = "denied"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class LoadStatus:
    state: LoadState = LoadState.PENDING
    message: str = ""
    count: int = 0
    fetched_at: datetime | None = None


class ResourceGraph:
    """Resources of one context plus the links between them.

    Built by a worker, then handed to the UI and treated as read-only until replaced.
    """

    def __init__(self) -> None:
        self._by_type: dict[str, dict[str, Resource]] = {}
        self._forward: dict[ResourceKey, dict[str, list[Ref]]] = {}
        self._reverse: dict[ResourceKey, dict[str, list[Ref]]] = {}
        self._status: dict[str, LoadStatus] = {}

    # ------------------------------------------------------------------ building

    def add(self, type_id: str, resources: Iterable[Resource]) -> None:
        bucket = self._by_type.setdefault(type_id, {})
        for res in resources:
            bucket[res.key.id] = res

    def set_status(self, type_id: str, status: LoadStatus) -> None:
        self._status[type_id] = status

    def link(self, relations_for: Callable[[str], Sequence[RelationDef]]) -> None:
        """(Re)compute every relation. Call once all types are loaded."""
        self._forward.clear()
        self._reverse.clear()
        for type_id, bucket in self._by_type.items():
            relations = relations_for(type_id)
            if not relations:
                continue
            for res in bucket.values():
                for relation in relations:
                    for target_id in relation.target_ids(res, self):
                        target = ResourceKey(relation.target, target_id)
                        resolved = self.get(target) is not None
                        self._forward.setdefault(res.key, {}).setdefault(relation.name, []).append(
                            Ref(relation.name, target, resolved)
                        )
                        if resolved:
                            self._reverse.setdefault(target, {}).setdefault(
                                relation.reverse, []
                            ).append(Ref(relation.reverse, res.key, True))

    def patched(
        self,
        keys: Iterable[ResourceKey],
        resources: Iterable[Resource],
        relations_for: Callable[[str], Sequence[RelationDef]],
    ) -> ResourceGraph:
        """A new graph where ``resources`` replace ``keys``; the others are gone (RES-10)."""
        graph = ResourceGraph()
        graph._by_type = {type_id: dict(bucket) for type_id, bucket in self._by_type.items()}
        graph._status = dict(self._status)
        found = {res.key: res for res in resources}
        changed = {*keys, *found}
        for key in changed:
            bucket = graph._by_type.setdefault(key.type_id, {})
            if key in found:
                bucket[key.id] = found[key]
            else:
                bucket.pop(key.id, None)
        for type_id in {key.type_id for key in changed}:
            if graph.is_loaded(type_id):
                count = len(graph._by_type[type_id])
                graph._status[type_id] = replace(graph._status[type_id], count=count)
        graph.link(relations_for)
        return graph

    # ------------------------------------------------------------------ reading

    def get(self, key: ResourceKey) -> Resource | None:
        return self._by_type.get(key.type_id, {}).get(key.id)

    def resources(self, type_id: str) -> Sequence[Resource]:
        return tuple(self._by_type.get(type_id, {}).values())

    def refs(self, key: ResourceKey) -> Mapping[str, Sequence[Ref]]:
        """Forward and reverse references of ``key``, grouped by relation name.

        Two types may refer to each other (an instance and its volumes); the same target
        under the same name is returned once.
        """
        merged: dict[str, dict[ResourceKey, Ref]] = {}
        for source in (self._forward.get(key, {}), self._reverse.get(key, {})):
            for name, refs in source.items():
                targets = merged.setdefault(name, {})
                for ref in refs:
                    targets.setdefault(ref.key, ref)
        return {name: list(targets.values()) for name, targets in merged.items()}

    def status(self, type_id: str) -> LoadStatus:
        return self._status.get(type_id, LoadStatus())

    def is_loaded(self, type_id: str) -> bool:
        return self.status(type_id).state is LoadState.OK

    def display_name(self, key: ResourceKey) -> str:
        res = self.get(key)
        return res.label if res is not None else key.id

    def by_name(self, refs: Iterable[Ref]) -> list[Ref]:
        """``refs`` in the order of the names people see."""
        return sorted(refs, key=lambda ref: (self.display_name(ref.key).casefold(), ref.key))

    def total(self) -> int:
        return sum(len(bucket) for bucket in self._by_type.values())
