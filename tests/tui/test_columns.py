"""Choosing columns and the sort order (TUI-09, CFG-04)."""

from textual.widgets import OptionList

from aws_ops_pane.config.state import ViewPrefs
from aws_ops_pane.core.view import default_view
from aws_ops_pane.tui.app import OpsPaneApp
from aws_ops_pane.tui.rows import visible_columns
from aws_ops_pane.tui.screens.columns import ColumnsScreen
from tests.helpers import network_registry
from tests.tui.fakes import FakeServices, make_app
from tests.tui.test_app import SIZE, on_main, row_ids, settle, table_of


def _shown(app: OpsPaneApp) -> list[str]:
    return [str(key.value) for key in table_of(app).columns]


def _options(app: OpsPaneApp) -> list[str]:
    options = app.screen.query_one("#columns-list", OptionList)
    return [str(options.get_option_at_index(i).prompt) for i in range(options.option_count)]


async def test_columns_are_chosen_saved_and_restored() -> None:  # TUI-09, CFG-04
    services = FakeServices()
    app = make_app(services)
    async with app.run_test(size=(160, 24)) as pilot:
        await settle(app, pilot)
        view_id = app.main.nav.current.view_id if app.main.nav.current else ""
        before = _shown(app)
        hidden = before[-1]
        await pilot.press("c")
        assert isinstance(app.screen, ColumnsScreen)
        assert all(option.startswith(("[x] ", "[ ] ")) for option in _options(app))
        await pilot.press(*hidden)  # the key matches whatever the display language
        await pilot.pause()
        await pilot.press("space", "enter")
        await settle(app, pilot)
        assert on_main(app) and _shown(app) == before[:-1]
        assert services.state.views[view_id].columns == before[:-1]

    again = make_app(services)
    async with again.run_test(size=(160, 24)) as pilot:
        await settle(again, pilot)
        assert _shown(again) == before[:-1]
        # choosing the default set again is stored as "no choice"
        await pilot.press("c", *hidden)
        await pilot.pause()
        await pilot.press("space", "enter")
        await settle(again, pilot)
        assert _shown(again) == before
        assert services.state.views[view_id].columns is None


async def test_column_dialog_cancel_move_and_empty_choice() -> None:  # TUI-09
    services = FakeServices()
    app = make_app(services)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        before = _shown(app)
        await pilot.press("c", "ctrl+j", "space")
        assert _options(app)[1].startswith("[ ]") and _options(app)[0].startswith("[x]")
        await pilot.press("ctrl+k", "space", "escape")
        await settle(app, pilot)
        assert _shown(app) == before and services.state.views == {}

        await pilot.press("c")
        for index, option in enumerate(_options(app)):
            if option.startswith("[x]"):
                app.screen.query_one("#columns-list", OptionList).highlighted = index
                await pilot.press("space")
        await pilot.press("enter")
        assert isinstance(app.screen, ColumnsScreen)  # at least one column is needed

        await pilot.press(*"zzz", "space")  # nothing to toggle
        assert len(_options(app)) == 1


async def test_sort_by_keyboard() -> None:  # TUI-02, CFG-04
    services = FakeServices()
    app = make_app(services)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        await pilot.press("j", "r", "enter")  # the subnets of a VPC
        await settle(app, pilot)
        ascending = row_ids(app)
        assert len(ascending) == 2
        await pilot.press("s", *"name", "enter")  # already sorted by it: reverse
        await settle(app, pilot)
        assert row_ids(app) == ascending[::-1]
        assert services.state.views["t.subnet"].sort == ("name", "desc")

    again = make_app(services)
    async with again.run_test(size=SIZE) as pilot:
        await settle(again, pilot)
        again.main.select_view("t.subnet")
        await settle(again, pilot)
        assert [rid for rid in row_ids(again) if rid in ascending] == ascending[::-1]


async def test_saved_preferences_that_no_longer_fit_are_ignored() -> None:  # CFG-05
    services = FakeServices()
    services.state.views["t.vpc"] = ViewPrefs(columns=["gone"], sort=("gone", "asc"))
    app = make_app(services)
    async with app.run_test(size=(160, 24)) as pilot:
        await settle(app, pilot)
        app.main.select_view("t.vpc")
        await settle(app, pilot)
        adapter = network_registry().get("t.vpc")
        assert adapter is not None
        assert _shown(app) == [column.key for column in visible_columns(default_view(adapter))]
