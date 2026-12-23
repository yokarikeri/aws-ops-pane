"""Text for the copy menu (docs/specs/03-tui-ux.md §3.7)."""

from collections.abc import Iterable, Sequence


def _cell(text: str) -> str:
    return "<br>".join(text.replace("|", r"\|").splitlines())


def _line(cells: Iterable[str]) -> str:
    return f"| {' | '.join(_cell(cell) for cell in cells)} |"


def table(headers: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    """A GitHub flavored Markdown table."""
    return "\n".join([_line(headers), _line(["---"] * len(headers)), *map(_line, rows)]) + "\n"
