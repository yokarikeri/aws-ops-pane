"""Column width allocation and truncation (docs/specs/03-tui-ux.md §3.3).

Widths are terminal cells, so full-width characters count as two.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass

from rich.cells import cell_len

from aws_ops_pane.core.adapter import Truncate

ELLIPSIS = "…"


@dataclass(frozen=True, slots=True)
class WidthSpec:
    natural: int
    """Width needed to show the header and every cell in full."""
    min_width: int
    max_width: int
    priority: int


def _take_start(text: str, width: int) -> str:
    """The longest prefix that fits in ``width`` cells."""
    used = 0
    for index, char in enumerate(text):
        used += cell_len(char)
        if used > width:
            return text[:index]
    return text


def _take_end(text: str, width: int) -> str:
    """The longest suffix that fits in ``width`` cells."""
    return _take_start(text[::-1], width)[::-1]


def truncate(text: str, width: int, mode: Truncate = "end") -> str:
    """Shorten ``text`` to at most ``width`` cells, marking the cut with an ellipsis."""
    text = " ".join(text.split("\n"))
    if width <= 0:
        return ""
    if cell_len(text) <= width:
        return text
    if width == 1:
        return ELLIPSIS
    room = width - 1
    if mode == "start":
        return ELLIPSIS + _take_end(text, room)
    if mode == "middle":
        head = (room + 1) // 2
        return _take_start(text, head) + ELLIPSIS + _take_end(text, room - head)
    return _take_start(text, room) + ELLIPSIS


def allocate(specs: Sequence[WidthSpec], available: int) -> list[int]:
    """Give each column a width so that the total fits ``available`` if possible.

    Every column starts at its natural width, capped at its maximum. While the total is
    too wide, the lowest-priority column that can still shrink gives up space, down to its
    minimum (or its natural width, if that is smaller: a column is never padded). If all
    columns are at their floor the result overflows and the table scrolls sideways.
    """
    widths = [min(spec.natural, spec.max_width) for spec in specs]
    floors = [min(spec.min_width, width) for spec, width in zip(specs, widths, strict=True)]
    excess = sum(widths) - available
    order = sorted(range(len(specs)), key=lambda index: (specs[index].priority, -index))
    for index in order:
        if excess <= 0:
            break
        give = min(excess, widths[index] - floors[index])
        if give > 0:
            widths[index] -= give
            excess -= give
    return widths


def fit(
    specs: Sequence[WidthSpec],
    available: int,
    *,
    padding: int = 0,
    keep: Collection[int] = (),
) -> list[int | None]:
    """Like ``allocate``, but hide columns (None) that do not fit even at their minimum.

    The lowest-priority column goes first. ``padding`` is the extra space every shown
    column takes; the columns whose index is in ``keep`` are never hidden.
    """
    shown = list(range(len(specs)))
    while True:
        room = max(available - padding * len(shown), 0)
        widths = allocate([specs[index] for index in shown], room)
        hideable = [index for index in shown if index not in keep]
        if sum(widths) <= room or not hideable:
            break
        shown.remove(min(hideable, key=lambda index: (specs[index].priority, -index)))
    by_index = dict(zip(shown, widths, strict=True))
    return [by_index.get(index) for index in range(len(specs))]
