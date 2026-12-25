"""A private AWS Emulator for the opt-in integration tests (DEV-07).

The emulator gets its own port and a temporary HOME, so neither an emulator the user
runs nor the user's AWS files are touched. It is stopped when the tests end.
"""

import os
import ssl
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.context import AwsContext, connect, find_profile
from aws_ops_pane.config.settings import Settings
from tests.aws_stack import Stack, build_stack

# The emulator's behavior is compared with AWS in this region only.
REGION = "us-west-2"
EMULATOR_ACCOUNT = "000000000000"
_BINARY = "aws-emulator"
_START_TIMEOUT_S = 30.0
_CREDENTIAL_ENV = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE")

type Connection = tuple[ClientFactory, AwsContext]


def _healthy(run_dir: Path) -> bool:
    context = ssl.create_default_context(cafile=str(run_dir / "ca.pem"))
    url = f"https://127.0.0.1:{run_dir.name}/__admin/health"
    try:
        with urllib.request.urlopen(url, context=context, timeout=2) as response:
            return bool(response.status == 200)
    except urllib.error.URLError:
        return False


def _wait_until_ready(process: subprocess.Popen[bytes], home: Path, log: Path) -> Path:
    """The directory with this run's config and credentials, named after its port."""
    deadline = time.monotonic() + _START_TIMEOUT_S
    while time.monotonic() < deadline and process.poll() is None:
        for credentials in home.glob(".aws/emulator/*/emulator_credentials"):
            if _healthy(credentials.parent):
                return credentials.parent
        time.sleep(0.2)
    pytest.fail(f"AWS Emulator did not start:\n{log.read_text()}")


@pytest.fixture(scope="session")
def emulator(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    home = tmp_path_factory.mktemp("emulator-home")
    log = home / "emulator.log"
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    argv = [_BINARY, "-p", "0", "-t", "off", "--idle-timeout", "600"]
    with log.open("wb") as output:
        try:
            process = subprocess.Popen(argv, env=env, stdout=output, stderr=subprocess.STDOUT)
        except FileNotFoundError:
            pytest.fail(f"{_BINARY} is not installed; run `mise run emulator:update`")
    try:
        yield _wait_until_ready(process, home, log)
    finally:
        process.terminate()
        process.wait(timeout=10)


@pytest.fixture(scope="session")
def connection(emulator: Path) -> Connection:
    """Connect the way the app does, and refuse anything but the emulator's account."""
    with pytest.MonkeyPatch.context() as patch:
        for name in _CREDENTIAL_ENV:
            patch.delenv(name, raising=False)
        patch.setenv("AWS_CONFIG_FILE", str(emulator / "config"))
        patch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(emulator / "emulator_credentials"))
        clients, context = connect(find_profile("default"), REGION, Settings())
        # Clients read the endpoint and the credentials when they are created.
        for service in ("sts", "iam", "ec2", "elbv2", "autoscaling", "acm", "route53"):
            endpoint = clients.client(service).meta.endpoint_url
            assert endpoint == f"https://127.0.0.1:{emulator.name}", endpoint
    assert context.account_id == EMULATOR_ACCOUNT, "not the emulator: refusing to continue"
    return clients, context


@pytest.fixture(scope="session")
def stack(connection: Connection) -> Stack:
    return build_stack(connection[0], REGION)
