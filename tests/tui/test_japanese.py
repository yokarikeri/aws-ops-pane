"""The Japanese catalog on screen (I18N-03, I18N-10)."""

import pytest
from rich.cells import cell_len

from aws_ops_pane import resources  # noqa: F401  (registers the adapters)
from aws_ops_pane.core import i18n
from aws_ops_pane.core.adapter import ColumnDef
from aws_ops_pane.core.graph import LoadState, LoadStatus
from aws_ops_pane.core.registry import registry
from aws_ops_pane.tui.widgets.sidebar import entry_text, inner_width
from tests.tui.fakes import FakeServices, make_app
from tests.tui.test_app import on_main, settle, static_text, table_of


@pytest.mark.parametrize("width", [80, 118, 160])
async def test_wide_characters_do_not_break_the_layout(width: int) -> None:
    i18n.set_language("ja")
    app = make_app(FakeServices())
    async with app.run_test(size=(width, 24)) as pilot:
        await settle(app, pilot)
        table = table_of(app)
        assert table.row_count > 0
        for column in table.ordered_columns:
            assert cell_len(column.label.plain) <= column.width
            for cell in table.get_column(column.key):
                assert cell_len(cell.plain) <= column.width
        for bar in ("#context-bar", "#key-hints"):
            assert cell_len(static_text(app, bar)) <= width
        assert "? ヘルプ" in static_text(app, "#key-hints")


def test_column_names_are_distinct_within_a_type() -> None:
    """Two columns of one table must not end up with the same translation."""
    i18n.set_language("ja")

    def names(columns: tuple[ColumnDef, ...]) -> list[str]:
        return [i18n.t(column.label) for column in columns]

    for adapter in registry.all():
        shown = names(adapter.columns)
        assert sorted(set(shown)) == sorted(shown), adapter.type_id


def test_sidebar_entries_keep_one_line_and_the_count() -> None:  # TUI-13, I18N-10
    i18n.set_language("ja")
    titles = [i18n.t(adapter.title) for adapter in registry.all()]
    width = inner_width(titles)
    assert width == 26
    for title in titles:
        text = entry_text(title, LoadStatus(LoadState.OK, count=1234), width)
        assert cell_len(text) == width and text.endswith(" 1234")
    assert inner_width(["VPCs"]) == 22


@pytest.mark.parametrize("key", ["c", "s", "y", "p", "ctrl+p"])
async def test_dialogs_fit_into_a_small_terminal(key: str) -> None:  # TUI-11
    i18n.set_language("ja")
    app = make_app(FakeServices(registry=registry))
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(app, pilot)
        app.main.select_view("ec2.vpc")
        await pilot.press(key)
        await settle(app, pilot)
        if on_main(app):  # nothing to copy in an empty table
            return
        dialog = app.screen.query_one(".dialog")
        for child in dialog.children:
            assert dialog.content_region.contains_region(child.region), child
