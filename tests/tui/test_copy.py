"""Copying as Markdown, text and JSON (TUI-10)."""

import json
import sys
from pathlib import Path

import pytest

from aws_ops_pane.tui import clipboard, markdown
from aws_ops_pane.tui.clipboard import ClipboardCommand, ClipboardError
from tests.tui.fakes import FakeServices, make_app
from tests.tui.test_app import SIZE, on_main, row_ids, settle


def test_markdown_table_escapes_cells() -> None:
    text = markdown.table(["Name", "Note"], [["web|01", "a\nb"], ["日本語", "-"]])
    assert text == "| Name | Note |\n| --- | --- |\n| web\\|01 | a<br>b |\n| 日本語 | - |\n"


@pytest.mark.parametrize(
    ("environ", "installed", "expected"),
    [
        ({"WSL_DISTRO_NAME": "x", "DISPLAY": ":0"}, {"clip.exe", "xclip"}, ["clip.exe", "xclip"]),
        ({"WAYLAND_DISPLAY": "w", "DISPLAY": ":0"}, {"wl-copy", "xsel"}, ["wl-copy", "xsel"]),
        ({}, {"xclip", "wl-copy"}, []),  # installed, but no display to talk to
        ({}, {"pbcopy"}, ["pbcopy"]),
    ],
)
def test_command_detection(
    environ: dict[str, str], installed: set[str], expected: list[str]
) -> None:
    found = clipboard.find_commands(environ, lambda name: name if name in installed else None)
    assert [command.name for command in found] == expected


@pytest.mark.parametrize(
    ("content", "encoding"), [(b"MZ\x90\x00", "utf-16-le"), (b"#!/bin/sh\n", "utf-8")]
)
def test_encoding_for_clip_exe(tmp_path: Path, content: bytes, encoding: str) -> None:
    """A wrapper script named clip.exe cut the text after one character when given UTF-16."""
    program = tmp_path / "clip.exe"
    program.write_bytes(content)
    environ = {"WSL_DISTRO_NAME": "x"}
    (command,) = clipboard.find_commands(
        environ, lambda name: str(program) if name == "clip.exe" else None
    )
    assert command.encoding == encoding


def test_copy_uses_the_first_command_that_works(tmp_path: Path) -> None:
    target = tmp_path / "clip"
    code = f"import sys; open({str(target)!r}, 'wb').write(sys.stdin.buffer.read())"
    works = ClipboardCommand((sys.executable, "-c", code), "utf-16-le")
    fails = ClipboardCommand((sys.executable, "-c", "raise SystemExit(1)"))
    missing = ClipboardCommand((str(tmp_path / "missing"),))

    assert clipboard.copy("値", "auto", [missing, fails, works]) == sys.executable
    assert target.read_bytes() == "値".encode("utf-16-le")
    assert clipboard.copy("x", "auto", [fails]) is None  # left to the terminal
    assert clipboard.copy("x", "osc52", [works]) is None
    with pytest.raises(ClipboardError):
        clipboard.copy("x", "command", [])


async def test_copy_menu() -> None:
    services = FakeServices()
    app = make_app(services)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)
        ids = row_ids(app)

        async def copy(choice: str) -> str:
            await pilot.press("y", *choice, "enter")
            await settle(app, pilot)
            assert on_main(app)
            return services.copied[-1]

        table = (await copy("table")).splitlines()
        assert len(table) == len(ids) + 2
        assert table[1].startswith("| --- |")
        row = await copy("row")
        assert row.startswith("| Item | Value |\n| --- | --- |\n") and ids[0] in row
        assert await copy("id") == ids[0]
        assert isinstance(json.loads(await copy("json")), dict)

        count = len(services.copied)
        await pilot.press("y", "escape")
        await settle(app, pilot)
        assert len(services.copied) == count


async def test_copy_reports_how_it_went() -> None:
    services = FakeServices()
    app = make_app(services)
    async with app.run_test(size=SIZE) as pilot:
        await settle(app, pilot)

        async def message() -> str:
            app.clear_notifications()
            await pilot.press("y", *"json", "enter")
            await settle(app, pilot)
            return " ".join(item.message for item in app._notifications)

        assert await message() == "Copied."
        services.copy_command = None
        assert "OSC 52" in await message()
        assert app.clipboard == services.copied[-1]
        services.copy_error = ClipboardError("no clipboard command works")
        assert await message() == "Could not copy: no clipboard command works"
