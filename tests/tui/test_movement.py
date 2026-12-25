"""Movement keys and the size of dialogs (TUI-05, TUI-17, TUI-18, TUI-19)."""

import pytest
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Input, OptionList, TabbedContent

from aws_ops_pane.core import i18n
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.registry import AdapterRegistry
from aws_ops_pane.tui.app import OpsPaneApp
from aws_ops_pane.tui.screens.detail import DetailScreen
from aws_ops_pane.tui.screens.dialogs import HelpScreen, PickerItem, PickerScreen
from aws_ops_pane.tui.widgets.panes import Dialog
from aws_ops_pane.tui.widgets.sidebar import Sidebar, SidebarPane
from tests.helpers import make_resource, network_graph
from tests.tui.fakes import FakeServices, make_app
from tests.tui.test_app import SIZE, on_main, row_ids, settle, static_text, table_of


def _tall_vpc(reg: AdapterRegistry) -> ResourceGraph:
    """The first VPC has more JSON than fits on a screen."""
    graph = network_graph(reg)
    raw = {f"Key{i:03}": i for i in range(100)}
    graph.add("t.vpc", [make_resource("t.vpc", "vpc-0", raw, name="a-tall-one")])
    graph.link(reg.relations_for)
    return graph


async def test_left_and_right_move_between_sidebar_and_table() -> None:  # TUI-18, TUI-19
    app = make_app(FakeServices())
    async with app.run_test(size=(120, 24)) as pilot:
        await settle(app, pilot)
        sidebar, table = app.main.query_one(Sidebar), table_of(app)
        for left, right in (("h", "l"), ("left", "right")):
            await pilot.press(left)
            assert sidebar.has_focus
            await pilot.press(right)
            assert table.has_focus

        await pilot.press("h", "j", "l")  # another type: opened, as with Enter
        await settle(app, pilot)
        assert static_text(app, "#breadcrumb") == "Subnets" and table.has_focus

        await pilot.press("h", "g", "tab")  # left without opening: the mark goes back
        await settle(app, pilot)
        assert static_text(app, "#breadcrumb") == "Subnets"
        assert sidebar.highlighted == sidebar.get_option_index("t.subnet")

        await pilot.press("r", "enter")  # a jump survives a visit to the sidebar
        await settle(app, pilot)
        depth = app.main.nav.depth
        assert depth == 2
        await pilot.press("h", "l")
        await settle(app, pilot)
        assert app.main.nav.depth == depth and table.has_focus


@pytest.mark.parametrize("width", [80, 120])
async def test_left_shows_a_folded_sidebar_for_the_moment(width: int) -> None:  # TUI-11, TUI-19
    services = FakeServices()
    services.state.ui.sidebar_collapsed = True
    app = make_app(services)
    async with app.run_test(size=(width, 24)) as pilot:
        await settle(app, pilot)
        sidebar, table = app.main.query_one(Sidebar), table_of(app)
        assert not app.main.query_one(SidebarPane).display
        await pilot.press("h")
        await settle(app, pilot)
        assert sidebar.has_focus and table.size.width == width  # drawn over the table
        await pilot.press("l")
        await settle(app, pilot)
        assert not app.main.query_one(SidebarPane).display and table.has_focus
        assert services.state.ui.sidebar_collapsed  # not remembered


async def test_letters_and_arrows_stay_in_the_filter() -> None:  # TUI-04, TUI-19
    app = make_app(FakeServices())
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        await pilot.press("slash", *"hjkl", "left", "H")
        box = app.main.query_one("#filter-input", Input)
        assert box.has_focus and box.value == "hjkHl"


async def test_table_scrolls_sideways_before_leaving() -> None:  # TUI-19
    app = make_app(FakeServices())
    async with app.run_test(size=(24, 12)) as pilot:
        await settle(app, pilot)
        table = table_of(app)
        if not table.allow_horizontal_scroll:
            table.add_column("wide", width=60)
            await pilot.pause()
        await pilot.press("l")
        await pilot.pause(0.5)
        assert table.scroll_x > 0 and table.has_focus
        for _ in range(20):
            if not table.has_focus:
                break
            await pilot.press("h")
            await pilot.pause(0.1)
        assert table.scroll_x == 0 and app.main.query_one(Sidebar).has_focus


async def test_home_end_and_pages() -> None:  # TUI-18
    app = make_app(FakeServices())
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        app.main.select_view("t.subnet")
        await pilot.pause()
        table = table_of(app)
        for key, row in (("end", 2), ("home", 0), ("pagedown", 2), ("pageup", 0)):
            await pilot.press(key)
            assert table.cursor_row == row, key


async def _tab(app: OpsPaneApp, pilot: Pilot[None], key: str) -> str:
    await pilot.press(key)
    await settle(app, pilot)
    return app.screen.query_one(TabbedContent).active


async def test_detail_scrolls_without_moving_the_focus() -> None:  # TUI-05, TUI-18, TUI-19
    app = make_app(FakeServices(graph_factory=_tall_vpc))
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        await pilot.press("enter")
        await settle(app, pilot)
        assert isinstance(app.screen, DetailScreen)
        assert await _tab(app, pilot, "h") == "overview"  # stops at the end
        assert await _tab(app, pilot, "l") == "related"
        assert await _tab(app, pilot, "right") == "json"
        assert await _tab(app, pilot, "l") == "json"

        pane = app.screen.focused
        assert isinstance(pane, Widget) and pane.max_scroll_y > 0
        await pilot.press("j", "j")
        await pilot.pause(0.5)
        assert pane.scroll_y == 2
        await pilot.press("k")
        await pilot.pause(0.5)
        assert pane.scroll_y == 1
        await pilot.press("G")
        await pilot.pause(1.5)
        assert pane.scroll_y == pane.max_scroll_y
        await pilot.press("tab")
        assert app.screen.focused is pane
        assert await _tab(app, pilot, "left") == "related"


async def test_related_tab_moves_with_j_and_k() -> None:  # TUI-05, TUI-18
    app = make_app(FakeServices())
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        await pilot.press("j", "enter")  # VPC "main"
        await settle(app, pilot)
        await pilot.press("l", "g", "j", "enter")  # the second subnet
        await settle(app, pilot)
        assert on_main(app)
        key = table_of(app).current_key
        assert key is not None and key.id == "subnet-a"
        assert set(row_ids(app)) == {"subnet-a", "subnet-b"}


@pytest.mark.parametrize("height", [24, 50])
async def test_dialog_uses_the_height_it_has(height: int) -> None:  # TUI-17
    app = make_app(FakeServices())
    async with app.run_test(size=(80, height)) as pilot:
        await settle(app, pilot)
        items = [PickerItem(str(i), f"item {i}") for i in range(100)]
        app.push_screen(PickerScreen("Title", items))
        await settle(app, pilot)
        dialog = app.screen.query_one(Dialog)
        options = app.screen.query_one(OptionList)
        assert dialog.outer_size.height == int(height * 0.8)
        assert options.region.bottom == dialog.content_region.bottom  # nothing left blank
        assert options.size.height == dialog.content_size.height - 4  # title, input, two gaps

        await pilot.press("pagedown")
        assert options.highlighted == options.size.height
        await pilot.press("pageup")
        assert options.highlighted == 0
        await pilot.press(*"99")
        await settle(app, pilot)
        assert options.option_count == 1
        assert dialog.outer_size.height == int(height * 0.8)  # the frame stays
        await pilot.resize_terminal(80, 20)
        await settle(app, pilot)
        assert dialog.outer_size.height == 16
        assert options.region.bottom == dialog.content_region.bottom


async def test_dialog_is_as_high_as_its_content() -> None:  # TUI-17
    app = make_app(FakeServices())
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(app, pilot)
        await pilot.press("c")
        await settle(app, pilot)
        dialog, options = app.screen.query_one(Dialog), app.screen.query_one(OptionList)
        assert options.size.height == options.option_count
        assert dialog.region.x == (80 - dialog.outer_size.width) // 2  # centred
        assert dialog.region.y > 0


async def test_help_scrolls_and_keeps_its_hint() -> None:  # TUI-14, TUI-17, TUI-18
    app = make_app(FakeServices())
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(app, pilot)
        await pilot.press("question_mark")
        await settle(app, pilot)
        assert isinstance(app.screen, HelpScreen)
        hint = app.screen.query_one(".dialog-hint")
        dialog = app.screen.query_one(Dialog)
        assert dialog.content_region.contains_region(hint.region)
        pane = app.screen.focused
        assert pane is not None and pane.max_scroll_y > 0
        await pilot.press("j")
        await pilot.pause(0.5)
        assert pane.scroll_y == 1


def _shown_types(app: OpsPaneApp) -> list[str]:
    sidebar = app.main.query_one(Sidebar)
    return [str(option.id) for option in sidebar.options if not option.disabled]


@pytest.mark.parametrize("width", [80, 120])
async def test_filter_narrows_the_types_in_the_sidebar(width: int) -> None:  # TUI-20
    app = make_app(FakeServices())
    async with app.run_test(size=(width, 24)) as pilot:
        await settle(app, pilot)
        i18n.set_language("ja")
        app.main.relabel()
        sidebar, pane = app.main.query_one(Sidebar), app.main.query_one(SidebarPane)
        everything = _shown_types(app)
        assert len(everything) == 2
        await pilot.press("h", "slash", *"SUBn")  # the English name, in the Japanese display
        await settle(app, pilot)
        box = pane.query_one(Input)
        assert box.has_focus and box.size.width == sidebar.size.width + 1  # and the border
        assert _shown_types(app) == ["t.subnet"]
        assert app.main.query_one("#filter-input", Input).value == ""
        app.action_refresh()  # a reload meanwhile disturbs nothing
        await settle(app, pilot)
        assert _shown_types(app) == ["t.subnet"]
        await pilot.press("enter")
        await settle(app, pilot)
        assert static_text(app, "#breadcrumb") == "サブネット"
        assert table_of(app).has_focus and not pane.filtering
        assert _shown_types(app) == everything
        assert pane.display == (width >= 100)


async def test_sidebar_filter_moves_and_is_cancelled() -> None:  # TUI-20
    app = make_app(FakeServices())
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(app, pilot)
        sidebar, pane = app.main.query_one(Sidebar), app.main.query_one(SidebarPane)
        await pilot.press("h", "slash", *"network", "down")  # the category: all of its types
        await settle(app, pilot)
        assert len(_shown_types(app)) == 2
        assert sidebar.highlighted == sidebar.get_option_index("t.subnet")
        await pilot.press("x", "enter")  # no match: nothing to open
        await settle(app, pilot)
        assert _shown_types(app) == [] and pane.query_one(Input).has_focus
        await pilot.press("escape")
        await settle(app, pilot)
        assert sidebar.has_focus and not pane.filtering and pane.display
        assert sidebar.highlighted == sidebar.get_option_index("t.vpc")
        await pilot.press("escape")
        await settle(app, pilot)
        assert not pane.display and table_of(app).has_focus

        await pilot.press("h", "slash", *"sub", "tab", "l")  # over the list
        await settle(app, pilot)
        assert static_text(app, "#breadcrumb") == "Subnets"
        await pilot.press("h", "slash", *"vpc", "tab", "tab")  # leaving ends the filter
        await settle(app, pilot)
        assert table_of(app).has_focus and not pane.filtering
        assert static_text(app, "#breadcrumb") == "Subnets"
        await pilot.press("slash", *"a")  # and the table keeps its own filter
        assert app.main.query_one("#filter-input", Input).value == "a"
