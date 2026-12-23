"""Navigation stack for related-resource jumps (docs/specs/03-tui-ux.md §3.5)."""

from collections.abc import Callable
from dataclasses import dataclass, replace

from aws_ops_pane.core.model import ResourceKey
from aws_ops_pane.core.view import SortDirection


@dataclass(frozen=True, slots=True)
class RelatedFilter:
    """Restricts a view to the resources related to ``origin`` via ``relation``."""

    origin: ResourceKey
    origin_label: str
    relation: str
    keys: frozenset[ResourceKey]


@dataclass(frozen=True, slots=True)
class ViewState:
    view_id: str
    related: RelatedFilter | None = None
    filter_text: str = ""
    sort: tuple[str, SortDirection] | None = None
    cursor: ResourceKey | None = None


class NavStack:
    """History of view states. The last entry is what is on screen."""

    def __init__(self) -> None:
        self._states: list[ViewState] = []

    @property
    def current(self) -> ViewState | None:
        return self._states[-1] if self._states else None

    @property
    def depth(self) -> int:
        return len(self._states)

    def states(self) -> tuple[ViewState, ...]:
        return tuple(self._states)

    def reset(self, state: ViewState) -> None:
        """Start over from ``state`` (choosing a type in the sidebar)."""
        self._states = [state]

    def clear(self) -> None:
        self._states = []

    def push(self, state: ViewState) -> None:
        self._states.append(state)

    def replace_current(self, state: ViewState) -> None:
        if not self._states:
            raise IndexError("navigation stack is empty")
        self._states[-1] = state

    def update_related(self, update: Callable[[ViewState, RelatedFilter], RelatedFilter]) -> None:
        """Recompute the related filter of every step that has one (after a refresh)."""
        self._states = [
            replace(state, related=update(state, state.related)) if state.related else state
            for state in self._states
        ]

    def pop(self) -> ViewState | None:
        """Go back one step. Returns the state now current, or None at the root."""
        if len(self._states) <= 1:
            return None
        self._states.pop()
        return self._states[-1]
