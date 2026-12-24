"""Drafts and the external editor (MUT-03, MUT-14)."""

import stat
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from aws_ops_pane.config.editor import missing_wait_flag
from aws_ops_pane.core.errors import AppError
from aws_ops_pane.mutation.editor import Draft, run_editor

NOW = datetime(2026, 12, 24, 1, 2, 3, tzinfo=UTC)


def test_draft_is_private_and_keeps_its_text(tmp_path: Path) -> None:
    directory = tmp_path / "drafts"
    draft = Draft.create(directory, "ec2.instance", "arn:x/y", "a: 日本\n", NOW)
    assert stat.S_IMODE(draft.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert draft.path.parent == directory and draft.path.suffix == ".yaml"
    assert draft.read() == "a: 日本\n"
    draft.path.write_bytes(b"\xef\xbb\xbfa: 1\n")
    assert draft.read() == "a: 1\n"
    draft.path.write_bytes(b"\x82\xa0")
    with pytest.raises(AppError):
        draft.read()
    draft.discard()
    assert not draft.path.exists()


def test_editor_with_arguments(tmp_path: Path) -> None:
    path = tmp_path / "with space.yaml"
    path.write_text("a")
    script = "import sys, pathlib; pathlib.Path(sys.argv[2]).write_text(sys.argv[1]); sys.exit(3)"
    assert run_editor([sys.executable, "-c", script, "--wait"], path) == 3
    assert path.read_text() == "--wait"
    with pytest.raises(AppError, match="editor"):
        run_editor(["/nonexistent/editor"], path)


@pytest.mark.parametrize(
    ("command", "flag"),
    [
        (["vim"], None),
        (["code"], "--wait"),
        (["/usr/bin/code", "-n"], "--wait"),
        (["code", "-w"], None),
        (["gvim"], "-f"),
    ],
)
def test_editors_that_do_not_wait(command: list[str], flag: str | None) -> None:
    assert missing_wait_flag(command) == flag
