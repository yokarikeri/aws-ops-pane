from pathlib import Path

import pytest

from aws_ops_pane.config import paths
from aws_ops_pane.config.settings import Settings, load_settings
from aws_ops_pane.core.errors import ConfigError

EXAMPLE = Path(__file__).parents[2] / "docs" / "examples" / "config.toml"


def test_missing_file_gives_defaults(tmp_path: Path) -> None:  # CFG-01
    settings = load_settings(tmp_path / "nope.toml")
    assert settings == Settings()
    assert settings.ui.language == "en"
    assert settings.ui.timezone == "local"
    assert settings.ui.datetime_format == "%Y-%m-%d %a %H:%M"
    assert settings.aws.max_concurrency == 8
    assert settings.audit.enabled is True


def test_example_config_is_valid() -> None:  # CFG-02
    settings = load_settings(EXAMPLE)
    assert settings.ui.timezone == "Asia/Tokyo"
    assert settings.aws.regions == ("ap-northeast-1", "us-east-1")
    assert settings.account_name("123456789012") == "dev"
    assert settings.browser_for("company-main") == "wsl-browse-msedge-work"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("[ui]\nlanguage = 'xx'\n", "ui.language"),
        ("[ui]\ntimezone = 'Mars/Olympus'\n", "ui.timezone"),
        ("[ui]\ndatetime_format = ''\n", "ui.datetime_format"),
        ("[ui]\nunknown_key = 1\n", "ui.unknown_key"),
        ("[aws]\nmax_concurrency = 0\n", "aws.max_concurrency"),
        ("[aws]\nmax_concurrency = 'many'\n", "aws.max_concurrency"),
        ("[nonsense]\na = 1\n", "nonsense"),
        ("[[profile_rules]]\nprotected = true\n", "profile_rules.0.match"),
    ],
)
def test_invalid_config_names_file_and_key(
    tmp_path: Path, text: str, expected: str
) -> None:  # CFG-02
    path = tmp_path / "config.toml"
    path.write_text(text)
    with pytest.raises(ConfigError) as info:
        load_settings(path)
    assert str(path) in str(info.value)
    assert expected in str(info.value)


def test_toml_syntax_error(tmp_path: Path) -> None:  # CFG-02
    path = tmp_path / "config.toml"
    path.write_text("[ui\n")
    with pytest.raises(ConfigError, match=r"config\.toml"):
        load_settings(path)


def test_profile_rules_first_match_wins() -> None:  # CTX-09
    settings = Settings.model_validate(
        {
            "profile_rules": [
                {"match": "prod-*", "protected": True},
                {"match": "*", "read_only": True},
            ]
        }
    )
    prod = settings.rule_for("prod-admin")
    assert prod is not None and prod.protected and not prod.read_only
    other = settings.rule_for("dev")
    assert other is not None and other.read_only
    assert Settings().rule_for("dev") is None


def test_account_name_and_browser_absent() -> None:  # CTX-07, CTX-11
    settings = Settings()
    assert settings.account_name("123456789012") is None
    assert settings.browser_for("any") is None
    assert settings.browser_for(None) is None


def test_paths_follow_xdg(
    isolated_environment: Path, monkeypatch: pytest.MonkeyPatch
) -> None:  # CFG-07
    root = isolated_environment
    assert paths.config_file() == root / "xdg-config" / "aws-ops-pane" / "config.toml"
    assert paths.state_file() == root / "xdg-state" / "aws-ops-pane" / "state.json"
    assert paths.log_file() == root / "xdg-state" / "aws-ops-pane" / "log" / "aws-ops-pane.log"
    assert paths.default_audit_dir() == root / "xdg-data" / "aws-ops-pane" / "audit"
    monkeypatch.setenv("AWS_OPS_PANE_CONFIG", str(root / "env.toml"))
    assert paths.config_file() == root / "env.toml"
    assert paths.config_file("/explicit.toml") == Path("/explicit.toml")


def test_paths_default_to_home(
    isolated_environment: Path, monkeypatch: pytest.MonkeyPatch
) -> None:  # CFG-07
    for name in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME"):
        monkeypatch.delenv(name)
    home = isolated_environment / "home"
    assert paths.config_file() == home / ".config" / "aws-ops-pane" / "config.toml"
    assert paths.default_audit_dir() == home / ".local" / "share" / "aws-ops-pane" / "audit"
    assert Settings().audit.resolved_dir() == paths.default_audit_dir()
