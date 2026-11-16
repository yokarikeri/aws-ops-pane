import pytest

from aws_ops_pane.config.settings import Settings
from aws_ops_pane.config.startup import CliArgs, resolve_startup
from aws_ops_pane.config.state import AppState, LastContext, UiState
from aws_ops_pane.core.errors import ConfigError

SETTINGS = Settings.model_validate(
    {
        "aws": {"default_profile": "cfg-profile", "default_region": "eu-west-1"},
        "ui": {"language": "en", "timezone": "Asia/Tokyo"},
    }
)
STATE = AppState(
    last_context=LastContext(profile="state-profile", region="us-west-2"),
    ui=UiState(timezone="UTC"),
)


def test_command_line_wins() -> None:  # CFG-06, CTX-03
    env = {"AWS_PROFILE": "env-profile", "AWS_REGION": "ap-south-1"}
    startup = resolve_startup(
        CliArgs(profile="arg", region="us-east-1", tz="local"), env, STATE, SETTINGS
    )
    assert (startup.profile, startup.region, startup.timezone) == ("arg", "us-east-1", "local")


def test_environment_beats_state() -> None:  # CFG-06, CTX-03
    env = {"AWS_PROFILE": "env-profile", "AWS_DEFAULT_REGION": "ap-south-1"}
    startup = resolve_startup(CliArgs(), env, STATE, SETTINGS)
    assert (startup.profile, startup.region) == ("env-profile", "ap-south-1")


def test_aws_region_beats_aws_default_region() -> None:  # CFG-06
    env = {"AWS_REGION": "ap-south-1", "AWS_DEFAULT_REGION": "ap-east-1"}
    assert resolve_startup(CliArgs(), env, STATE, SETTINGS).region == "ap-south-1"


def test_state_beats_config() -> None:  # CFG-06, CTX-03
    startup = resolve_startup(CliArgs(), {}, STATE, SETTINGS)
    assert (startup.profile, startup.region, startup.timezone) == (
        "state-profile",
        "us-west-2",
        "UTC",
    )


def test_config_is_the_last_resort() -> None:  # CFG-06
    startup = resolve_startup(CliArgs(), {}, AppState(), SETTINGS)
    assert (startup.profile, startup.region) == ("cfg-profile", "eu-west-1")
    assert (startup.language, startup.timezone) == ("en", "Asia/Tokyo")


def test_nothing_configured_means_ask() -> None:  # CTX-03
    startup = resolve_startup(CliArgs(), {}, AppState(), Settings())
    assert startup.profile is None and startup.region is None


def test_remembered_region_only_applies_to_remembered_profile() -> None:  # CTX-03
    startup = resolve_startup(CliArgs(profile="other"), {}, STATE, Settings())
    assert startup.profile == "other" and startup.region is None


def test_read_only_flag() -> None:  # CFG-06
    assert resolve_startup(CliArgs(read_only=True), {}, AppState(), Settings()).read_only


@pytest.mark.parametrize("args", [CliArgs(lang="xx"), CliArgs(tz="Mars/Olympus")])
def test_invalid_overrides_are_config_errors(args: CliArgs) -> None:  # CFG-02
    with pytest.raises(ConfigError):
        resolve_startup(args, {}, AppState(), Settings())
