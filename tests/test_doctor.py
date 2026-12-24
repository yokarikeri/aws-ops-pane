"""``aws-ops-pane doctor`` (CFG-08)."""

import os
from pathlib import Path

import pytest

from aws_ops_pane import cli
from aws_ops_pane.doctor import Finding, Level, examine


def _find(
    tmp_path: Path, config: str = "", environ: dict[str, str] | None = None, installed: str = ""
) -> dict[str, Finding]:
    path = tmp_path / "config.toml"
    if config:
        path.write_text(config)
    names = installed.split()
    found = examine(
        path,
        tmp_path / "audit",
        environ or {},
        lambda name: f"/bin/{name}" * (name in names) or None,
    )
    return {finding.subject: finding for finding in found}


def test_nothing_installed_and_no_config(tmp_path: Path) -> None:
    found = _find(tmp_path)
    levels = {subject: finding.level for subject, finding in found.items()}
    assert levels == {
        "aws": Level.PROBLEM,
        "git": Level.PROBLEM,
        "config file": Level.OK,
        "editor": Level.PROBLEM,
        "clipboard": Level.NOTE,
        "audit directory": Level.OK,
        "AWS profiles": Level.PROBLEM,
    }
    assert "vi" in found["editor"].detail
    assert "does not exist" in found["config file"].detail


def test_versions_editor_and_clipboard(tmp_path: Path) -> None:
    Path(os.environ["AWS_CONFIG_FILE"]).write_text("[profile dev]\nregion = us-east-1\n")
    found = _find(
        tmp_path,
        environ={"EDITOR": "code --wait", "DISPLAY": ":0"},
        installed="git code xclip",
    )
    assert found["git"].level is Level.OK and found["git"].detail.startswith("git version")
    assert found["editor"].detail == "/bin/code --wait ($EDITOR)"
    assert found["clipboard"].detail == "xclip"
    assert found["AWS profiles"] == Finding(Level.OK, "AWS profiles", "1")


def test_config_choices_are_honoured(tmp_path: Path) -> None:
    config = '[editor]\ncommand = "hx"\n[ui]\nclipboard = "command"\n'
    found = _find(tmp_path, config, {"EDITOR": "vi"}, "hx")
    assert found["editor"].detail == "/bin/hx (editor.command)"
    assert found["clipboard"].level is Level.PROBLEM


def test_visual_wins_over_editor(tmp_path: Path) -> None:  # MUT-03
    environ = {"VISUAL": "vim", "EDITOR": "code --wait"}
    found = _find(tmp_path, environ=environ, installed="vim code")
    assert found["editor"].detail == "/bin/vim ($VISUAL)"


def test_broken_config_does_not_stop_the_other_checks(tmp_path: Path) -> None:
    found = _find(tmp_path, "[ui]\nlanguage = 'xx'\n")
    assert found["config file"].level is Level.PROBLEM
    assert "ui.language" in found["config file"].detail
    assert len(found) == 7


def test_audit_directory(tmp_path: Path) -> None:
    audit = tmp_path / "audit"
    audit.mkdir()
    assert _find(tmp_path)["audit directory"].level is Level.NOTE
    (audit / ".git").mkdir()
    assert _find(tmp_path)["audit directory"].level is Level.OK
    (audit / ".git").rmdir()
    audit.rmdir()
    audit.write_text("a file is in the way")
    assert _find(tmp_path)["audit directory"].level is Level.PROBLEM


def test_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = tmp_path / "broken.toml"
    config.write_text("nonsense")
    assert cli.main(["--config", str(config), "--lang", "ja", "doctor"]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert any(line.startswith("[問題] 設定ファイル: ") for line in lines)
