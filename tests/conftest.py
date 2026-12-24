"""Shared fixtures. Every test runs isolated from the user's AWS and XDG files (DEV-05)."""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from aws_ops_pane.core import i18n, timefmt

_AWS_ENV_TO_CLEAR = (
    "AWS_PROFILE",
    "AWS_DEFAULT_PROFILE",
    "AWS_SESSION_TOKEN",
    "AWS_REGION",
    "AWS_ENDPOINT_URL",
    "AWS_CA_BUNDLE",
    "AWS_WEB_IDENTITY_TOKEN_FILE",
    "AWS_ROLE_ARN",
    "AWS_ROLE_SESSION_NAME",
    "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
    "AWS_CONTAINER_CREDENTIALS_FULL_URI",
    "AWS_CONTAINER_AUTHORIZATION_TOKEN",
    "AWS_OPS_PANE_CONFIG",
)

TEST_REGION = "ap-northeast-1"


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Dummy credentials, empty AWS config files, private XDG directories."""
    for name in _AWS_ENV_TO_CLEAR:
        monkeypatch.delenv(name, raising=False)
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)  # set when the tests run in the pre-commit hook
    aws_dir = tmp_path / "aws"
    aws_dir.mkdir()
    (aws_dir / "config").write_text("")
    (aws_dir / "credentials").write_text("")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(aws_dir / "config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(aws_dir / "credentials"))
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", TEST_REGION)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    yield tmp_path


@pytest.fixture(autouse=True)
def default_locale() -> Iterator[None]:
    """English, UTC and the default format for every test; restored afterwards."""
    i18n.set_language("en")
    timefmt.set_timezone("UTC")
    timefmt.set_datetime_format(timefmt.DEFAULT_DATETIME_FORMAT)
    yield
    i18n.set_language("en")
    timefmt.set_timezone("UTC")
    timefmt.set_datetime_format(timefmt.DEFAULT_DATETIME_FORMAT)


@pytest.fixture
def aws_config(isolated_environment: Path) -> Path:
    """Path of the (initially empty) AWS config file used by the test."""
    return isolated_environment / "aws" / "config"
