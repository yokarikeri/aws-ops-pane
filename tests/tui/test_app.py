"""Screen flows driven through Textual's Pilot with fake services."""

from pathlib import Path

import boto3
from moto import mock_aws
from rich.cells import cell_len
from textual.pilot import Pilot
from textual.widgets import Input, OptionList, Static, TabbedContent

from aws_ops_pane import resources  # noqa: F401  (registers the adapters)
from aws_ops_pane.aws.context import AwsContext
from aws_ops_pane.config.settings import Settings
from aws_ops_pane.config.startup import Startup
from aws_ops_pane.core.errors import AccessDeniedError, AppError, AwsApiError
from aws_ops_pane.core.graph import LoadState, LoadStatus, ResourceGraph
from aws_ops_pane.core.model import ResourceKey
from aws_ops_pane.core.registry import AdapterRegistry, registry
from aws_ops_pane.tui.app import OpsPaneApp
from aws_ops_pane.tui.screens.detail import DetailScreen
from aws_ops_pane.tui.screens.dialogs import ConfirmScreen, HelpScreen, PickerScreen
from aws_ops_pane.tui.screens.main import BREADCRUMB_SEPARATOR
from aws_ops_pane.tui.services import AwsServices
from aws_ops_pane.tui.widgets.bars import context_text, region_name
from aws_ops_pane.tui.widgets.resource_table import ResourceTable
from aws_ops_pane.tui.widgets.sidebar import Sidebar, SidebarPane
from aws_ops_pane.tui.widths import ELLIPSIS
from tests.conftest import TEST_REGION
from tests.helpers import make_resource, network_graph, network_registry
from tests.tui.fakes import FakeServices, make_app, text_of

SIZE = (100, 24)


async def settle(app: OpsPaneApp, pilot: Pilot[None]) -> None:
    """Wait until workers have finished and their UI updates are applied."""
    for _ in range(3):
        await app.workers.wait_for_complete()
        await pilot.pause()


def on_main(app: OpsPaneApp) -> bool:
    current: object = app.screen
    return current is app.main


def crumbs(*parts: str) -> str:
    return BREADCRUMB_SEPARATOR.join(parts)


def table_of(app: OpsPaneApp) -> ResourceTable:
    return app.main.query_one(ResourceTable)


def static_text(app: OpsPaneApp, selector: str) -> str:
    return text_of(app.main.query_one(selector, Static))


def row_ids(app: OpsPaneApp) -> list[str]:
    table = table_of(app)
    keys = [table.key_at(index) for index in range(table.row_count)]
    return [key.id for key in keys if key is not None]


async def test_start_connects_loads_and_shows_the_first_view() -> None:  # TUI-01, CTX-05
    services = FakeServices(
        settings=Settings.model_validate({"accounts": {"123456789012": {"name": "dev-acct"}}})
    )
    app = make_app(services)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        assert services.connects == [("dev", "ap-northeast-1", False)]
        assert services.loads == 1
        bar = static_text(app, "#context-bar")
        for expected in (
            "Asia Pacific (Tokyo)",
            "dev-acct (123456789012)",
            "Admin/alice",
            "UTC",
        ):
            assert expected in bar
        assert "2026" not in bar and "aws-ops-pane" not in bar
        assert static_text(app, "#breadcrumb") == "VPCs"
        assert static_text(app, "#count") == "2 / 2"
        assert row_ids(app) == ["vpc-2", "vpc-1"]  # sorted by name: dev, main
        sidebar = app.main.query_one(Sidebar)
        prompts = [str(sidebar.get_option_at_index(i).prompt) for i in range(sidebar.option_count)]
        assert prompts[0] == "Network"
        assert prompts[1].split() == ["VPCs", "2"] and prompts[2].split() == ["Subnets", "3"]
        hints = static_text(app, "#key-hints")
        assert "/ Filter" in hints and "e Edit" in hints
        assert services.state.last_context.profile == "dev"  # CFG-04
        assert services.state.last_context.region == "ap-northeast-1"


async def test_filter_narrows_incrementally_and_escape_clears() -> None:  # TUI-04
    app = make_app(FakeServices())
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        app.main.select_view("t.subnet")
        await pilot.pause()
        assert static_text(app, "#count") == "3 / 3"
        await pilot.press("slash")
        assert app.main.query_one("#filter-input", Input).has_focus
        await pilot.press("M", "A", "I")
        await pilot.pause()
        assert row_ids(app) == ["subnet-b", "subnet-a"]  # both subnets of VPC "main"
        assert static_text(app, "#count") == "2 / 3"
        await pilot.press("N", "space", "p", "u", "b")
        await pilot.pause()
        assert row_ids(app) == ["subnet-a"]
        await pilot.press("enter")  # keep the filter, go back to the table
        assert table_of(app).has_focus and row_ids(app) == ["subnet-a"]
        await pilot.press("slash", "x", "x")
        await pilot.pause()
        assert row_ids(app) == []
        assert static_text(app, "#table-message") == "Nothing matches the filter."
        await pilot.press("escape")
        await pilot.pause()
        assert static_text(app, "#count") == "3 / 3"
        assert app.main.query_one("#filter-input", Input).value == ""
        assert table_of(app).has_focus


async def test_related_jump_and_back_restores_position() -> None:  # TUI-06, TUI-07
    app = make_app(FakeServices())
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        app.main.select_view("t.subnet")
        await pilot.pause()
        await pilot.press("slash", "1", "0", "enter")
        await pilot.press("j")  # second row: private-b
        await pilot.pause()
        assert table_of(app).current_key == ResourceKey("t.subnet", "subnet-b")

        await pilot.press("r")
        await pilot.pause()
        assert isinstance(app.screen, PickerScreen)
        await pilot.press("enter")
        await pilot.pause()
        assert on_main(app)
        assert static_text(app, "#breadcrumb") == crumbs("Subnets", "private-b", "VPC")
        assert row_ids(app) == ["vpc-1"]
        assert app.main.query_one("#filter-input", Input).value == ""
        sidebar = app.main.query_one(Sidebar)
        assert sidebar.highlighted == sidebar.get_option_index("t.vpc")

        # one level deeper: VPC -> its subnets
        await pilot.press("r")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert row_ids(app) == ["subnet-b", "subnet-a"]
        assert app.main.nav.depth == 3

        await pilot.press("escape")
        await pilot.pause()
        assert row_ids(app) == ["vpc-1"]
        await pilot.press("escape")
        await pilot.pause()
        assert static_text(app, "#breadcrumb") == "Subnets"
        assert app.main.query_one("#filter-input", Input).value == "10"  # the filter is back
        assert table_of(app).current_key == ResourceKey("t.subnet", "subnet-b")  # and the cursor
        assert app.main.nav.depth == 1


async def test_detail_tabs_and_jump_from_related_tab() -> None:  # TUI-05, TUI-06
    app = make_app(FakeServices())
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        await pilot.press("j", "enter")  # VPC "main"
        await pilot.pause()
        detail = app.screen
        assert isinstance(detail, DetailScreen)
        assert text_of(detail.query_one("#detail-title", Static)) == "main  (vpc-1)"
        assert detail.query_one(TabbedContent).active == "overview"
        await pilot.press("3")
        await pilot.pause()
        assert detail.query_one(TabbedContent).active == "json"
        await pilot.press("2")
        await pilot.pause()
        related = detail.query_one("#detail-related", OptionList)
        labels = [str(related.get_option_at_index(i).prompt) for i in range(related.option_count)]
        assert labels == ["Subnets (2)", "  private-b  (subnet-b)", "  public-a  (subnet-a)"]
        await pilot.press("enter")  # private-b
        await pilot.pause()
        assert on_main(app)
        assert static_text(app, "#breadcrumb") == crumbs("VPCs", "main", "Subnets")
        assert table_of(app).current_key == ResourceKey("t.subnet", "subnet-b")


async def test_detail_closes_with_escape() -> None:  # TUI-05
    app = make_app(FakeServices())
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, DetailScreen)
        await pilot.press("escape")
        await pilot.pause()
        assert on_main(app) and app.main.nav.depth == 1


async def test_refresh_reloads_and_keeps_the_cursor() -> None:  # TUI-08, RES-08
    services = FakeServices()
    app = make_app(services)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        await pilot.press("j")
        await pilot.pause()
        before = table_of(app).current_key
        assert before == ResourceKey("t.vpc", "vpc-1")
        old_graph = app.main.graph
        await pilot.press("ctrl+r")
        await settle(app, pilot)
        assert services.loads == 2
        assert app.main.graph is not old_graph
        assert table_of(app).current_key == before


async def test_keyboard_navigation_keys() -> None:  # TUI-02
    app = make_app(FakeServices())
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        app.main.select_view("t.subnet")
        await pilot.pause()
        table = table_of(app)
        await pilot.press("G")
        assert table.cursor_row == 2
        await pilot.press("g")
        assert table.cursor_row == 0
        await pilot.press("j", "j", "k")
        assert table.cursor_row == 1


async def test_sidebar_selects_a_view_and_resets_history() -> None:  # TUI-01, TUI-07
    app = make_app(FakeServices())
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        await pilot.press("r")
        await pilot.pause()
        await pilot.press("enter")  # jump somewhere first
        await pilot.pause()
        sidebar = app.main.query_one(Sidebar)
        sidebar.focus()
        sidebar.highlighted = sidebar.get_option_index("t.subnet")
        await pilot.press("enter")
        await pilot.pause()
        assert static_text(app, "#breadcrumb") == "Subnets"
        assert app.main.nav.depth == 1
        assert table_of(app).has_focus


async def test_header_click_sorts() -> None:  # TUI-02
    app = make_app(FakeServices())
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        assert row_ids(app) == ["vpc-2", "vpc-1"]
        table = table_of(app)
        column = table.ordered_columns[2]  # CIDR
        table.post_message(ResourceTable.HeaderSelected(table, column.key, 2, column.label))
        await pilot.pause()
        assert row_ids(app) == ["vpc-1", "vpc-2"]  # 10.0 < 10.1
        column = table.ordered_columns[2]
        assert str(column.label).endswith("▲")
        table.post_message(ResourceTable.HeaderSelected(table, column.key, 2, column.label))
        await pilot.pause()
        assert row_ids(app) == ["vpc-2", "vpc-1"]


async def test_cells_are_truncated_to_fit_a_narrow_terminal() -> None:  # TUI-03
    def long_names(reg: AdapterRegistry) -> ResourceGraph:
        graph = network_graph(reg)
        graph.add(
            "t.vpc",
            [
                make_resource(
                    "t.vpc",
                    "vpc-0123456789abcdef0",
                    {"CidrBlock": "10.9.0.0/16"},
                    name="本番環境の共有ネットワーク-production",
                )
            ],
        )
        graph.link(reg.relations_for)
        return graph

    app = make_app(FakeServices(graph_factory=long_names))
    async with app.run_test(size=(60, 20)) as pilot:
        await settle(app, pilot)
        table = table_of(app)
        total = sum(column.width + 2 * table.cell_padding for column in table.ordered_columns)
        assert total <= table.size.width
        names = [str(table.get_row_at(i)[0]) for i in range(table.row_count)]
        ids = [str(table.get_row_at(i)[1]) for i in range(table.row_count)]
        assert any(name.endswith(ELLIPSIS) for name in names)
        assert any(ELLIPSIS in rid and rid.startswith("vpc-") and rid.endswith("0") for rid in ids)
        widths = [column.width for column in table.ordered_columns]
        assert all(cell_len(name) <= widths[0] for name in names)
        # search still sees the full text
        await pilot.press("slash", "p", "r", "o", "d", "u", "c", "t", "i", "o", "n")
        await pilot.pause()
        assert row_ids(app) == ["vpc-0123456789abcdef0"]


async def test_denied_type_is_marked_and_explained() -> None:  # TUI-13, RES-07
    def partially_denied(reg: AdapterRegistry) -> ResourceGraph:
        graph = ResourceGraph()
        graph.add("t.vpc", [make_resource("t.vpc", "vpc-1", name="main")])
        graph.set_status("t.vpc", LoadStatus(LoadState.OK, count=1))
        graph.set_status(
            "t.subnet", LoadStatus(LoadState.DENIED, "Access denied: ec2:DescribeSubnets")
        )
        graph.link(reg.relations_for)
        return graph

    app = make_app(FakeServices(graph_factory=partially_denied))
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        assert row_ids(app) == ["vpc-1"]  # the other type is still shown
        sidebar = app.main.query_one(Sidebar)
        subnet_entry = str(sidebar.get_option_at_index(sidebar.get_option_index("t.subnet")).prompt)
        assert subnet_entry.split() == ["Subnets", "⚠"]
        app.main.select_view("t.subnet")
        await pilot.pause()
        assert static_text(app, "#table-message") == "Access denied: ec2:DescribeSubnets"
        assert row_ids(app) == []


async def test_help_lists_the_real_bindings() -> None:  # TUI-14
    app = make_app(FakeServices())
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        await pilot.press("question_mark")
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, HelpScreen)
        entries = dict(screen._entries)
        assert entries["/"] == "Filter" and entries["^R"] == "Refresh" and entries["r"] == "Related"
        assert entries["G End"] == "Go to the last row" and entries["p"] == "Profile / Region"
        await pilot.press("p")  # app-level keys must not act underneath a dialog
        await pilot.pause()
        assert app.screen is screen
        await pilot.press("escape")
        await pilot.pause()
        assert on_main(app)


async def test_picker_when_no_profile_is_known() -> None:  # CTX-01, CTX-02, CTX-03
    services = FakeServices()
    app = make_app(services, profile=None, region=None)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        picker = app.screen
        assert isinstance(picker, PickerScreen)
        options = picker.query_one(OptionList)
        first = str(options.get_option_at_index(0).prompt)
        assert first == "dev  123456789012  Admin  ap-northeast-1  [main]"
        await pilot.press("s", "t", "a", "t")
        await pilot.pause()
        assert options.option_count == 1
        await pilot.press("enter")
        await settle(app, pilot)
        regions = app.screen
        assert isinstance(regions, PickerScreen) and regions is not picker
        await pilot.press("down", "enter")  # second region
        await settle(app, pilot)
        assert on_main(app)
        assert services.connects == [("static-no-region", "us-east-1", False)]
        assert "US East (N. Virginia)" in static_text(app, "#context-bar")


async def test_picker_navigation_keys_and_cancel() -> None:  # CTX-01
    services = FakeServices()
    app = make_app(services, profile=None, region=None)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        options = app.screen.query_one(OptionList)
        assert options.highlighted == 0
        await pilot.press("ctrl+j")
        assert options.highlighted == 1
        await pilot.press("ctrl+k")
        assert options.highlighted == 0
        await pilot.press("x", "y", "z")
        await pilot.pause()
        assert str(options.get_option_at_index(0).prompt) == "No match."
        await pilot.press("enter")  # nothing selectable: stays open
        await pilot.pause()
        assert isinstance(app.screen, PickerScreen)
        await pilot.press("escape")
        await pilot.pause()
        assert on_main(app) and services.connects == []


async def test_profile_without_region_asks_for_one() -> None:  # CTX-02, CTX-03
    services = FakeServices()
    app = make_app(services, profile="static-no-region", region=None)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        assert isinstance(app.screen, PickerScreen)
        await pilot.press("enter")
        await settle(app, pilot)
        assert services.connects == [("static-no-region", "ap-northeast-1", False)]


async def test_switching_context_discards_graph_and_history() -> None:  # CTX-08
    services = FakeServices()
    app = make_app(services)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        await pilot.press("r")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert app.main.nav.depth == 2
        await pilot.press("p")
        await pilot.pause()
        await pilot.press("enter")  # dev
        await settle(app, pilot)
        await pilot.press("e", "u", "enter")  # eu-west-1
        await settle(app, pilot)
        assert services.connects[-1] == ("dev", "eu-west-1", False)
        assert "Europe (Ireland)" in static_text(app, "#context-bar")
        assert app.main.nav.depth == 1 and static_text(app, "#breadcrumb") == "VPCs"
        assert services.state.last_context.region == "eu-west-1"


async def test_expired_session_offers_login_then_retries() -> None:  # CTX-06, CTX-07
    settings = Settings.model_validate({"sso_sessions": {"main": {"browser": "my-browser"}}})
    services = FakeServices(settings=settings)
    services.expired = True
    app = make_app(services)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        confirm = app.screen
        assert isinstance(confirm, ConfirmScreen)
        message = text_of(confirm.query_one("#confirm-message", Static))
        assert "aws sso login --profile dev" in message
        assert services.connects == []
        await pilot.press("y")
        await settle(app, pilot)
        (command,) = services.logins
        assert command.argv == ("aws", "sso", "login", "--profile", "dev")
        assert command.env == {"BROWSER": "my-browser"}
        assert services.connects == [("dev", "ap-northeast-1", False)]
        assert on_main(app) and row_ids(app) == ["vpc-2", "vpc-1"]


async def test_declining_login_stays_unauthenticated() -> None:  # CTX-06
    services = FakeServices()
    services.expired = True
    app = make_app(services)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        await pilot.press("n")
        await settle(app, pilot)
        assert services.logins == [] and services.connects == []
        assert app.connection is None
        assert "No context" in static_text(app, "#context-bar")


async def test_failed_login_does_not_connect() -> None:  # CTX-06
    services = FakeServices()
    services.expired = True
    services.login_exit_code = 1
    app = make_app(services)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        await pilot.press("y")
        await settle(app, pilot)
        assert len(services.logins) == 1 and services.connects == []
        assert app.connection is None


async def test_expired_profile_without_login_command_only_explains() -> None:  # CTX-06
    services = FakeServices()
    services.expired = True
    app = make_app(services, profile="static-no-region", region="us-east-1")
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        assert on_main(app)  # no confirmation dialog
        assert services.logins == []


async def test_unknown_profile_and_load_failure_are_reported() -> None:  # CTX-04
    services = FakeServices()
    app = make_app(services, profile="ghost")
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        assert app.connection is None and services.loads == 0

    services = FakeServices()
    services.load_error = AwsApiError("boom")
    app = make_app(services)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        assert app.connection is not None and app.main.graph is None
        assert "Loading" not in static_text(app, "#context-bar")


async def test_read_only_flag_is_shown() -> None:  # CTX-09
    services = FakeServices()
    app = make_app(services, read_only=True)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        assert services.connects == [("dev", "ap-northeast-1", True)]
        assert "READ-ONLY" in static_text(app, "#context-bar")


async def test_end_to_end_with_real_services_and_moto(aws_config: Path) -> None:  # CAT-01
    aws_config.write_text(
        "[profile static]\naws_access_key_id = testing\naws_secret_access_key = testing\n"
    )
    with mock_aws():
        ec2 = boto3.client("ec2", region_name=TEST_REGION)
        vpc_id = ec2.create_vpc(
            CidrBlock="10.0.0.0/16",
            TagSpecifications=[{"ResourceType": "vpc", "Tags": [{"Key": "Name", "Value": "e2e"}]}],
        )["Vpc"]["VpcId"]
        subnet_id = ec2.create_subnet(VpcId=vpc_id, CidrBlock="10.0.1.0/24")["Subnet"]["SubnetId"]

        app = make_app_with_real_services()
        async with app.run_test(size=(120, 30)) as pilot:
            await settle(app, pilot)
            assert "123456789012" in static_text(app, "#context-bar")
            assert vpc_id in row_ids(app)
            app.main.select_view("ec2.subnet")
            await pilot.pause()
            await pilot.press("slash", *subnet_id, "enter")
            await pilot.pause()
            assert row_ids(app) == [subnet_id]
            await pilot.press("r")
            await pilot.pause()
            picker = app.screen
            assert isinstance(picker, PickerScreen)
            await pilot.press("v", "p", "c", "enter")
            await pilot.pause()
            assert row_ids(app) == [vpc_id]
            assert static_text(app, "#breadcrumb") == crumbs("Subnets", subnet_id, "VPC")


def make_app_with_real_services() -> OpsPaneApp:
    services = AwsServices(Settings(), registry)
    return OpsPaneApp(services, Startup("static", TEST_REGION, "en", "UTC", read_only=False))


async def test_context_bar_keeps_the_essentials_when_narrow() -> None:  # CTX-05, CTX-09
    app = make_app(FakeServices(), read_only=True)
    async with app.run_test(size=(110, 24)) as pilot:
        await settle(app, pilot)
        wide = static_text(app, "#context-bar")
        assert "Asia Pacific (Tokyo)" in wide and "UTC" in wide
        for width in (60, 54):
            await pilot.resize_terminal(width, 24)
            await settle(app, pilot)
            bar = static_text(app, "#context-bar")
            assert cell_len(bar) <= width - 2  # padding
            for essential in ("Adm", "123456789012", "ap-northeast-1", "READ-ONLY"):
                assert essential in bar
        await pilot.resize_terminal(110, 24)
        await settle(app, pilot)
        assert static_text(app, "#context-bar") == wide


def test_context_bar_shortens_the_caller_last() -> None:  # CTX-05, TUI-11
    context = AwsContext(
        "dev",
        "eu-west-1",
        "123456789012",
        caller_arn="arn:aws:sts::123456789012:assumed-role/a-very-long-role-name/alice",
        account_name="shared",
    )

    def bar(width: int) -> str:
        text = context_text(context, loading=True, width=width).plain
        assert cell_len(text) <= width
        return text

    caller = "a-very-long-role-name/alice"
    full = f"Europe (Ireland) │ shared (123456789012) │ {caller} │ UTC │ Loading…"
    assert bar(200) == full
    assert bar(cell_len(full) - 1) == full.replace("Europe (Ireland)", "eu-west-1")
    assert bar(65) == f"eu-west-1 │ shared (123456789012) │ {caller}"
    short = bar(45)
    assert short.startswith("eu-west-1 │ 123456789012 │ a-very")
    assert ELLIPSIS in short and short.endswith("alice")


def test_region_without_a_name_is_shown_by_its_code() -> None:  # CTX-05
    assert region_name("ap-northeast-1") == "Asia Pacific (Tokyo)"
    assert region_name("xx-new-1") == "xx-new-1"


async def test_regions_are_found_by_name() -> None:  # CTX-02
    services = FakeServices()
    app = make_app(services, profile="static-no-region", region=None)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        options = app.screen.query_one(OptionList)
        assert str(options.get_option_at_index(0).prompt).split("  ") == [
            "ap-northeast-1",
            "Asia Pacific (Tokyo)",
        ]
        await pilot.press(*"ireland", "enter")
        await settle(app, pilot)
        assert services.connects == [("static-no-region", "eu-west-1", False)]


async def test_sidebar_folds_on_a_narrow_terminal() -> None:  # TUI-11
    services = FakeServices()
    app = make_app(services)
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(app, pilot)
        sidebar = app.main.query_one(Sidebar)
        table = table_of(app)
        assert not app.main.query_one(SidebarPane).display and table.size.width == 80

        for close in ("b", "escape", "tab"):
            await pilot.press("b")
            await settle(app, pilot)
            assert app.main.query_one(SidebarPane).display and sidebar.has_focus
            assert table.size.width == 80  # drawn over the table, not beside it
            await pilot.press(close)
            await settle(app, pilot)
            assert not app.main.query_one(SidebarPane).display and table.has_focus

        await pilot.press("b", "down", "enter")
        await settle(app, pilot)
        assert static_text(app, "#breadcrumb") == "Subnets"
        assert not app.main.query_one(SidebarPane).display and table.has_focus
        assert not services.state.ui.sidebar_collapsed  # temporary: not remembered

        await pilot.resize_terminal(120, 24)
        await settle(app, pilot)
        assert app.main.query_one(SidebarPane).display and table.size.width < 120


async def test_sidebar_choice_is_remembered_on_a_wide_terminal() -> None:  # TUI-11, CFG-04
    services = FakeServices()
    app = make_app(services)
    async with app.run_test(size=(120, 24)) as pilot:
        await settle(app, pilot)
        sidebar = app.main.query_one(Sidebar)
        sidebar.focus()
        await pilot.press("b")
        await settle(app, pilot)
        assert not app.main.query_one(SidebarPane).display and table_of(app).has_focus
        assert table_of(app).size.width == 120
        assert services.state.ui.sidebar_collapsed

    again = make_app(services)
    async with again.run_test(size=(120, 24)) as pilot:
        await settle(again, pilot)
        assert not again.main.query_one(SidebarPane).display
        await pilot.press("b")
        await settle(again, pilot)
        assert again.main.query_one(SidebarPane).display
        assert not services.state.ui.sidebar_collapsed


async def test_hidden_columns_are_counted_and_still_searched() -> None:  # TUI-11, TUI-04
    app = make_app(FakeServices())
    async with app.run_test(size=(36, 24)) as pilot:
        await settle(app, pilot)
        app.main.select_view("t.subnet")
        await settle(app, pilot)
        shown = [column.key.value for column in table_of(app).ordered_columns]
        assert shown[0] == "name" and "cidr" not in shown
        assert static_text(app, "#count") == f"3 / 3  hidden columns: {4 - len(shown)}"
        await pilot.press("slash", *"10.1.1", "enter")
        await settle(app, pilot)
        assert row_ids(app) == ["subnet-c"]


async def test_key_hints_drop_the_least_important_first() -> None:  # TUI-11
    app = make_app(FakeServices())
    async with app.run_test(size=(170, 24)) as pilot:
        await settle(app, pilot)
        assert "q Quit" in static_text(app, "#key-hints")
        for width in (80, 60, 40):
            await pilot.resize_terminal(width, 24)
            await settle(app, pilot)
            hints = static_text(app, "#key-hints")
            assert cell_len(hints) <= width - 2
            assert "? Help" in hints and "/ Filter" in hints
            assert "q Quit" not in hints


async def test_detail_shows_the_tables_of_the_adapter() -> None:  # TUI-05, CAT-02
    adapter = registry.get("ec2.security-group")
    assert adapter is not None
    rule = {"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443}
    raw = {"IpPermissions": [{**rule, "IpRanges": [{"CidrIp": "192.0.2.0/24"}]}]}
    res = make_resource("ec2.security-group", "sg-1", raw, name="web")
    graph = ResourceGraph()
    app = make_app(FakeServices())
    async with app.run_test(size=(80, 40)) as pilot:
        await settle(app, pilot)
        app.push_screen(DetailScreen(res, adapter, graph, frozenset()))
        await settle(app, pilot)
        titles = [text_of(item) for item in app.screen.query(".detail-table-title").results(Static)]
        assert titles == ["Inbound rules (1)", "Outbound rules (0)"]
        assert len(app.screen.query(".detail-table")) == 1  # nothing to draw for no rows
        lines = ["".join(s.text for s in strip) for strip in app.screen._compositor.render_strips()]
        assert any(line.split() == ["tcp", "443", "192.0.2.0/24", "-"] for line in lines), (
            "\n".join(lines)
        )


async def test_only_a_region_switch_hands_over_the_previous_graph() -> None:  # CTX-08
    services = FakeServices()
    app = make_app(services)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        first = app.main.graph
        app.open_context("dev", "us-east-1")
        await settle(app, pilot)
        await pilot.press("ctrl+r")
        await settle(app, pilot)
        app.open_context("static-no-region", "eu-west-1")
        await settle(app, pilot)
        assert services.previous == [None, first, None, None]


async def test_lazy_details_are_fetched_once_until_refresh() -> None:  # RES-09
    reg = network_registry()
    adapter = reg.get("t.vpc")
    assert adapter is not None
    type(adapter).lazy = True
    services = FakeServices(registry=reg)
    app = make_app(services)

    async def open_first() -> str:
        await pilot.press("enter")
        await settle(app, pilot)
        status = text_of(app.screen.query_one("#detail-status", Static))
        await pilot.press("escape")
        await settle(app, pilot)
        return status

    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        services.enrich_error = AppError("not today")
        assert await open_first() == "Could not load more details: not today"
        services.enrich_error = AccessDeniedError("not allowed", action="iam:GetRole")
        assert "Access denied: iam:GetRole" in await open_first()
        services.enrich_error = None
        assert await open_first() == ""  # a failure is retried
        assert app.main.graph is not None
        res = app.main.graph.get(ResourceKey("t.vpc", "vpc-2"))
        assert res is not None and res.extra == {"Note": "details of vpc-2"}
        await open_first()
        assert services.enriched == ["vpc-2"] * 3  # kept: not fetched again
        await pilot.press("ctrl+r")
        await settle(app, pilot)
        await open_first()
        assert len(services.enriched) == 4


async def test_types_without_lazy_details_do_not_call_aws() -> None:  # RES-09
    services = FakeServices()
    app = make_app(services)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        await pilot.press("enter")
        await settle(app, pilot)
        assert services.enriched == []


async def test_refresh_follows_the_relation_again() -> None:  # TUI-06, RES-08
    def changed(reg: AdapterRegistry) -> ResourceGraph:
        """One more subnet in the VPC, which has a new name."""
        graph = network_graph(reg)
        vpc = make_resource("t.vpc", "vpc-1", {"CidrBlock": "10.0.0.0/16"}, name="renamed")
        graph.add("t.vpc", [vpc])
        graph.add("t.subnet", [make_resource("t.subnet", "subnet-new", {"VpcId": "vpc-1"})])
        graph.link(reg.relations_for)
        return graph

    def without_vpc(reg: AdapterRegistry, state: LoadState) -> ResourceGraph:
        full, graph = network_graph(reg), ResourceGraph()
        graph.add("t.subnet", full.resources("t.subnet"))
        graph.set_status("t.subnet", full.status("t.subnet"))
        graph.set_status("t.vpc", LoadStatus(state))
        graph.link(reg.relations_for)
        return graph

    services = FakeServices()
    app = make_app(services)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        await pilot.press("j", "r", "enter")  # VPC "main" -> its subnets
        await settle(app, pilot)
        assert set(row_ids(app)) == {"subnet-a", "subnet-b"}

        services.graph_factory = changed
        await pilot.press("ctrl+r")
        await settle(app, pilot)
        both = {"subnet-a", "subnet-b", "subnet-new"}
        assert set(row_ids(app)) == both
        assert static_text(app, "#breadcrumb") == crumbs("VPCs", "renamed", "Subnets")

        # the VPCs could not be read this time: keep what is known
        services.graph_factory = lambda reg: without_vpc(reg, LoadState.DENIED)
        await pilot.press("ctrl+r")
        await settle(app, pilot)
        assert set(row_ids(app)) == {"subnet-a", "subnet-b"}  # the third is gone

        # the VPC has been deleted
        services.graph_factory = lambda reg: without_vpc(reg, LoadState.OK)
        await pilot.press("ctrl+r")
        await settle(app, pilot)
        assert row_ids(app) == []
