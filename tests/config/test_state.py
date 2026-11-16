import json
from pathlib import Path

from aws_ops_pane.config.state import AppState, LastContext, ViewPrefs, load_state, save_state


def test_round_trip(tmp_path: Path) -> None:  # CFG-04
    path = tmp_path / "deep" / "state.json"
    state = AppState(last_context=LastContext(profile="dev-admin", region="ap-northeast-1"))
    state.ui.language = "en"
    state.views["ec2.instance"] = ViewPrefs(columns=["name", "id"], sort=("name", "asc"))
    save_state(path, state)
    assert load_state(path) == state
    assert json.loads(path.read_text())["schema"] == 1
    assert list(path.parent.iterdir()) == [path]  # no temp file left behind


def test_missing_file_gives_defaults(tmp_path: Path) -> None:  # CFG-04
    assert load_state(tmp_path / "state.json") == AppState()


def test_broken_file_gives_defaults(tmp_path: Path) -> None:  # CFG-05
    path = tmp_path / "state.json"
    path.write_text("{ not json")
    assert load_state(path) == AppState()
    path.write_text('{"last_context": "wrong type"}')
    assert load_state(path) == AppState()


def test_unknown_schema_is_ignored(tmp_path: Path) -> None:  # CFG-05
    path = tmp_path / "state.json"
    path.write_text('{"schema": 99, "last_context": {"profile": "x", "region": "y"}}')
    assert load_state(path) == AppState()


def test_state_never_contains_account_or_credentials(tmp_path: Path) -> None:  # CTX-10
    path = tmp_path / "state.json"
    save_state(path, AppState(last_context=LastContext(profile="p", region="r")))
    text = path.read_text()
    assert "testing" not in text  # the dummy secret from the environment
    assert set(json.loads(text)) == {"schema", "last_context", "ui", "views"}
