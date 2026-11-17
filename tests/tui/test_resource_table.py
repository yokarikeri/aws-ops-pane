from rich.cells import cell_len
from textual.app import App, ComposeResult

from aws_ops_pane.core.adapter import ColumnDef, name_column
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.view import ViewDef
from aws_ops_pane.tui.rows import build_rows
from aws_ops_pane.tui.widgets.resource_table import ResourceTable
from aws_ops_pane.tui.widths import ELLIPSIS
from tests.helpers import make_resource

COLUMNS = (
    name_column(),
    ColumnDef("az", "col.az", "Zone", min_width=6, max_width=16, truncate="start", priority=70),
    ColumnDef("free_ips", "col.free_ips", "Free", kind="number", min_width=4, max_width=8),
)
VIEW = ViewDef("t.subnet", "view.ec2.subnet", "nav.network", "t.subnet", COLUMNS)


class TableApp(App[None]):
    def compose(self) -> ComposeResult:
        yield ResourceTable(id="table")


def _graph() -> ResourceGraph:
    graph = ResourceGraph()
    graph.add(
        "t.subnet",
        [
            make_resource(
                "t.subnet",
                "subnet-1",
                {"Zone": "ap-northeast-1a", "Free": 251},
                name="a-rather-long-subnet-name-for-a-narrow-table",
            ),
            make_resource("t.subnet", "subnet-2", {"Zone": "ap-northeast-1c", "Free": 4091}),
        ],
    )
    return graph


async def test_short_headers_stay_readable_and_zones_keep_their_end() -> None:  # TUI-03
    app = TableApp()
    async with app.run_test(size=(40, 10)) as pilot:
        table = app.query_one(ResourceTable)
        rows = build_rows(VIEW, _graph(), COLUMNS)
        table.show(COLUMNS, rows, None, available_width=34, cursor=None)
        await pilot.pause()
        headers = [str(column.label) for column in table.ordered_columns]
        assert headers == ["Name", "AZ", "Free IPs"]  # not "Fre…"
        widths = [column.width for column in table.ordered_columns]
        assert sum(widths) + 2 * len(widths) + 2 <= 34
        name, zone, free = (str(cell) for cell in table.get_row_at(0))
        assert name.endswith(ELLIPSIS) and cell_len(name) == widths[0]
        assert zone == ELLIPSIS + "st-1a"  # the distinguishing end of the zone name survives
        assert free == "251"
        assert str(table.get_row_at(1)[1]) == ELLIPSIS + "st-1c"


async def test_wide_table_shows_everything_in_full() -> None:  # TUI-03
    app = TableApp()
    async with app.run_test(size=(120, 10)) as pilot:
        table = app.query_one(ResourceTable)
        rows = build_rows(VIEW, _graph(), COLUMNS)
        table.show(COLUMNS, rows, ("name", "asc"), available_width=110, cursor=rows[1].key)
        await pilot.pause()
        assert [str(cell) for cell in table.get_row_at(0)] == [
            "a-rather-long-subnet-name-for-a…",  # capped at the column's max width (32)
            "ap-northeast-1a",
            "251",
        ]
        assert str(table.ordered_columns[0].label) == "Name ▲"
        assert table.current_key == rows[1].key
