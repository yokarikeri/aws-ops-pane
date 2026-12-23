"""Command palette, language and time zone (TUI-12, I18N-06, I18N-09)."""

from datetime import UTC, datetime

from textual.widgets import OptionList

from aws_ops_pane.core import i18n, timefmt
from aws_ops_pane.tui.screens.dialogs import HelpScreen, PickerScreen
from tests.tui.fakes import FakeServices, make_app
from tests.tui.test_app import on_main, row_ids, settle, static_text, table_of

SIZE = (170, 30)


async def test_palette_runs_views_and_commands() -> None:  # TUI-12
    services = FakeServices()
    app = make_app(services)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        await pilot.press("ctrl+p", *"t.subnet", "enter")
        await settle(app, pilot)
        state = app.main.nav.current
        assert on_main(app) and state is not None and state.view_id == "t.subnet"

        await pilot.press("ctrl+p", *"refresh", "enter")  # an action of the app
        await settle(app, pilot)
        assert services.loads == 2

        await pilot.press("ctrl+p", *"sidebar", "enter")  # an action of the main screen
        await settle(app, pilot)
        assert app.main.sidebar_collapsed

        await pilot.press("ctrl+p", *"help", "enter")
        await settle(app, pilot)
        assert isinstance(app.screen, HelpScreen)
        await pilot.press("ctrl+p")  # not on top of a dialog
        assert isinstance(app.screen, HelpScreen)


async def test_language_switch_keeps_the_place() -> None:  # I18N-06
    services = FakeServices()
    app = make_app(services)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        await pilot.press("j", "r", "enter")
        await settle(app, pilot)
        rows, depth = row_ids(app), app.main.nav.depth
        columns = [str(key.value) for key in table_of(app).columns]

        await pilot.press("ctrl+p", *"language", "enter")
        await settle(app, pilot)
        assert isinstance(app.screen, PickerScreen)
        await pilot.press(*"ja", "enter")
        await settle(app, pilot)
        assert i18n.get_language() == "ja" and services.state.ui.language == "ja"
        assert "? ヘルプ" in static_text(app, "#key-hints")
        assert (row_ids(app), app.main.nav.depth) == (rows, depth)
        assert [str(key.value) for key in table_of(app).columns] == columns
        assert "名前" in table_of(app).ordered_columns[0].label.plain

        # the English names still find things
        await pilot.press("ctrl+p", *"language")
        await pilot.pause()
        options = app.screen.query_one("#picker-list", OptionList)
        assert options.option_count == 1
        assert options.get_option_at_index(0).prompt == "言語"


async def test_time_zone_switch() -> None:  # I18N-09
    services = FakeServices()
    app = make_app(services)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        assert "UTC" in static_text(app, "#context-bar")
        await pilot.press("ctrl+p", *"time zone", "enter")
        await settle(app, pilot)
        await pilot.press(*"asia/tokyo", "enter")
        await settle(app, pilot)
        assert "JST" in static_text(app, "#context-bar")
        assert services.state.ui.timezone == "Asia/Tokyo"
        assert timefmt.fmt_dt(datetime(2026, 1, 1, tzinfo=UTC)) == "2026-01-01 Thu 09:00"
