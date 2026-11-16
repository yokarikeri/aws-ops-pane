"""Registry of resource adapters. Registering an adapter is all it takes to add a type."""

from collections.abc import Sequence

from aws_ops_pane.core.adapter import RelationDef, ResourceAdapter


class AdapterRegistry:
    def __init__(self) -> None:
        self._adapters: dict[str, ResourceAdapter] = {}

    def register[A: ResourceAdapter](self, cls: type[A]) -> type[A]:
        adapter = cls()
        if adapter.type_id in self._adapters:
            raise ValueError(f"adapter already registered: {adapter.type_id}")
        self._adapters[adapter.type_id] = adapter
        return cls

    def get(self, type_id: str) -> ResourceAdapter | None:
        return self._adapters.get(type_id)

    def all(self) -> tuple[ResourceAdapter, ...]:
        """Adapters in registration order."""
        return tuple(self._adapters.values())

    def relations_for(self, type_id: str) -> Sequence[RelationDef]:
        adapter = self._adapters.get(type_id)
        return adapter.relations if adapter is not None else ()


registry = AdapterRegistry()
"""The application-wide registry that ``@register`` fills."""


def register[A: ResourceAdapter](cls: type[A]) -> type[A]:
    return registry.register(cls)
