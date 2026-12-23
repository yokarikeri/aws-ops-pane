from rich.cells import cell_len

from aws_ops_pane.core.adapter import Truncate
from aws_ops_pane.tui.widths import ELLIPSIS, WidthSpec, allocate, fit, truncate


def test_text_that_fits_is_unchanged() -> None:  # TUI-03
    assert truncate("web-01", 6) == "web-01"
    assert truncate("", 5) == ""


def test_truncate_end_middle_start() -> None:  # TUI-03
    text = "i-0123456789abcdef0"
    assert truncate(text, 8) == "i-01234" + ELLIPSIS
    assert truncate(text, 8, "middle") == "i-01" + ELLIPSIS + "ef0"
    assert truncate(text, 8, "start") == ELLIPSIS + "abcdef0"
    modes: tuple[Truncate, ...] = ("end", "middle", "start")
    for mode in modes:
        assert cell_len(truncate(text, 8, mode)) == 8


def test_truncate_tiny_widths() -> None:  # TUI-03
    assert truncate("abcdef", 1) == ELLIPSIS
    assert truncate("abcdef", 0) == ""
    assert truncate("abcdef", 2) == "a" + ELLIPSIS


def test_full_width_characters_count_as_two_cells() -> None:  # TUI-03, I18N-10
    text = "本番ウェブサーバー"  # 9 characters, 18 cells
    assert cell_len(text) == 18
    assert truncate(text, 18) == text
    shortened = truncate(text, 9)
    assert shortened == "本番ウェ" + ELLIPSIS
    assert cell_len(shortened) <= 9
    assert cell_len(truncate(text, 8, "middle")) <= 8
    assert cell_len(truncate("a本b番c", 4, "start")) <= 4


def test_newlines_become_spaces() -> None:
    assert truncate("a\nb", 10) == "a b"


def test_natural_widths_are_used_when_they_fit() -> None:  # TUI-03
    specs = [WidthSpec(10, 6, 40, 100), WidthSpec(50, 6, 30, 50), WidthSpec(2, 6, 20, 10)]
    assert allocate(specs, 200) == [10, 30, 2]  # capped at max; never padded up to min


def test_low_priority_columns_shrink_first() -> None:  # TUI-03
    specs = [WidthSpec(20, 8, 40, 100), WidthSpec(20, 6, 40, 50), WidthSpec(20, 6, 40, 10)]
    assert allocate(specs, 50) == [20, 20, 10]
    assert allocate(specs, 40) == [20, 14, 6]
    assert allocate(specs, 30) == [18, 6, 6]


def test_overflow_when_everything_is_at_minimum() -> None:  # TUI-03
    specs = [WidthSpec(20, 8, 40, 100), WidthSpec(20, 6, 40, 50)]
    assert allocate(specs, 5) == [8, 6]


def test_minimum_never_exceeds_the_natural_width() -> None:  # TUI-03
    specs = [WidthSpec(30, 8, 40, 100), WidthSpec(13, 18, 18, 80)]  # a CIDR column: min 18
    assert allocate(specs, 30) == [17, 13]  # the CIDR keeps its 13 cells, the name shrinks
    assert allocate(specs, 10) == [8, 13]


def test_no_columns() -> None:
    assert allocate([], 80) == []


def test_columns_that_do_not_fit_are_hidden_by_priority() -> None:  # TUI-11
    specs = [WidthSpec(20, 8, 40, 100), WidthSpec(20, 10, 40, 40), WidthSpec(20, 10, 40, 60)]
    assert fit(specs, 66, padding=2) == [20, 20, 20]
    assert fit(specs, 34, padding=2) == [8, 10, 10]
    assert fit(specs, 33, padding=2) == [19, None, 10]  # the freed space goes to the others
    assert fit(specs, 5, padding=2, keep={0}) == [8, None, None]  # overflows, never empty
    assert fit(specs, 33, padding=2, keep={0, 1}) == [19, 10, None]
    assert fit([], 80) == []
