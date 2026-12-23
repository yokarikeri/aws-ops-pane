"""The Japanese catalog on screen (I18N-03, I18N-10)."""

import pytest
from rich.cells import cell_len

from aws_ops_pane import resources  # noqa: F401  (registers the adapters)
from aws_ops_pane.core import i18n
from aws_ops_pane.core.adapter import ColumnDef
from aws_ops_pane.core.registry import registry
from tests.tui.fakes import FakeServices, make_app
from tests.tui.test_app import settle, static_text, table_of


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
