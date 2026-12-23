import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from aws_ops_pane import __version__, cli
from aws_ops_pane.config import paths
from aws_ops_pane.config.startup import CliArgs, Startup
from aws_ops_pane.config.state import AppState, LastContext, save_state
from aws_ops_pane.core import i18n, timefmt
from aws_ops_pane.tui.app import OpsPaneApp
from tests.conftest import TEST_REGION


@pytest.fixture
def launched(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[OpsPaneApp]]:
    """Replace the runner so that main() builds the app without starting a terminal UI."""
    apps: list[OpsPaneApp] = []

    def run(app: OpsPaneApp) -> int:
        apps.append(app)
        return 0

    monkeypatch.setattr("aws_ops_pane.tui.runner.run", run)
    handlers = logging.getLogger().handlers[:]
    yield apps
    for handler in logging.getLogger().handlers:
        if handler not in handlers:
            handler.close()
    logging.getLogger().handlers = handlers


def startup_of(app: OpsPaneApp) -> Startup:
    return app._startup


def test_version(capsys: pytest.CaptureFixture[str]) -> None:  # DEV-03
    with pytest.raises(SystemExit) as info:
        cli.main(["--version"])
    assert info.value.code == 0
    assert capsys.readouterr().out.strip() == f"aws-ops-pane {__version__}"


def test_arguments_are_parsed() -> None:  # CFG-06
    args = cli.parse_args(
        [
            "--profile",
            "p",
            "--region",
            "r",
            "--read-only",
            "--config",
            "c.toml",
            "--audit-dir",
            "a",
            "--lang",
            "en",
            "--tz",
            "UTC",
        ]
    )
    assert args == CliArgs("p", "r", True, "c.toml", "a", "en", "UTC")
    assert cli.parse_args([]) == CliArgs()


def test_main_applies_precedence_and_starts_the_app(
    launched: list[OpsPaneApp], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:  # CFG-06, CTX-03
    config = tmp_path / "config.toml"
    config.write_text(
        '[ui]\ntimezone = "Asia/Tokyo"\ndatetime_format = "%Y/%m/%d"\n'
        '[aws]\ndefault_profile = "from-config"\n'
    )
    save_state(
        paths.state_file(),
        AppState(last_context=LastContext(profile="from-state", region="us-west-2")),
    )
    monkeypatch.setenv("AWS_PROFILE", "from-env")

    assert cli.main(["--config", str(config), "--region", "eu-west-1"]) == 0
    (app,) = launched
    startup = startup_of(app)
    assert (startup.profile, startup.region) == ("from-env", "eu-west-1")
    assert timefmt.get_timezone() == "Asia/Tokyo" and i18n.get_language() == "en"
    assert app.services.settings.ui.datetime_format == "%Y/%m/%d"
    assert [a.type_id for a in app.services.registry.all()][:1] == ["ec2.vpc"]
    assert paths.log_file().exists()  # logging goes to a file, never to stdout


def test_main_without_any_configuration(launched: list[OpsPaneApp]) -> None:  # CFG-01
    assert cli.main([]) == 0
    startup = startup_of(launched[0])
    assert startup.profile is None and not startup.read_only
    assert startup.region == TEST_REGION  # from AWS_DEFAULT_REGION, set for every test
    assert (startup.language, startup.timezone) == ("en", "local")


def test_invalid_config_is_reported_and_nothing_starts(
    launched: list[OpsPaneApp], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:  # CFG-02
    config = tmp_path / "config.toml"
    config.write_text('[ui]\nlanguage = "xx"\n')
    assert cli.main(["--config", str(config)]) == 2
    err = capsys.readouterr().err
    assert str(config) in err and "ui.language" in err
    assert launched == []


def test_invalid_time_zone_argument(
    launched: list[OpsPaneApp], capsys: pytest.CaptureFixture[str]
) -> None:  # CFG-02
    assert cli.main(["--tz", "Mars/Olympus"]) == 2
    assert "unknown time zone" in capsys.readouterr().err
    assert launched == []


def test_library_loggers_are_quiet(launched: list[OpsPaneApp]) -> None:  # CTX-10
    cli.main([])
    assert logging.getLogger("botocore").level == logging.WARNING
    assert logging.getLogger().level == logging.INFO
