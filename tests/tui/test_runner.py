"""Leaving the app while a load is still waiting for AWS (RES-06)."""

import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
_SCRIPT = """
import atexit, sys, time
from aws_ops_pane.tui.runner import run
from tests.tui.fakes import FakeServices, make_app

class Services(FakeServices):
    def load(self, *args, **kwargs):
        time.sleep(float(sys.argv[1]))
        return super().load(*args, **kwargs)

async def quit_early(pilot):
    await pilot.pause(0.3)
    await pilot.press("q")

atexit.register(print, "clean exit")
code = run(make_app(Services()), headless=True, auto_pilot=quit_early)
print("returned", code)
"""


@pytest.mark.parametrize(
    ("load_seconds", "output"),
    [("30", ""), ("0", "returned 0\nclean exit\n")],
    ids=["loading", "idle"],
)
def test_quit_does_not_wait_for_the_load(load_seconds: str, output: str) -> None:
    started = time.monotonic()
    done = subprocess.run(
        [sys.executable, "-c", _SCRIPT, load_seconds],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=25,
        check=False,
    )
    assert (done.returncode, done.stdout, done.stderr) == (0, output, "")
    assert time.monotonic() - started < 20
