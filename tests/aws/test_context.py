from pathlib import Path
from typing import cast

import pytest
from botocore.exceptions import (
    ClientError,
    EndpointConnectionError,
    NoCredentialsError,
    ProfileNotFound,
    SSOTokenLoadError,
    TokenRetrievalError,
    UnauthorizedSSOTokenError,
)
from moto import mock_aws

from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.context import (
    AwsContext,
    ProfileInfo,
    ProfileKind,
    _registered_name,
    connect,
    find_profile,
    list_profiles,
    list_regions,
    login_command,
)
from aws_ops_pane.aws.errors import map_exception
from aws_ops_pane.config.settings import Settings
from aws_ops_pane.core.errors import (
    AccessDeniedError,
    AuthExpiredError,
    AwsApiError,
    CredentialsError,
)

CONFIG = """
[sso-session company-main]
sso_start_url = https://example.awsapps.com/start
sso_region = ap-northeast-1

[profile dev-admin]
sso_session = company-main
sso_account_id = 123456789012
sso_role_name = AdministratorAccess
region = ap-northeast-1

[profile legacy-sso]
sso_start_url = https://example.awsapps.com/start
sso_region = us-east-1
sso_account_id = 210987654321
sso_role_name = ReadOnly

[profile chained]
role_arn = arn:aws:iam::111122223333:role/path/Deployer
source_profile = dev-admin

[profile console]
login_session = arn:aws:iam::123456789012:user/alice

[profile static]
aws_access_key_id = testing
aws_secret_access_key = testing
"""


@pytest.fixture
def profiles(aws_config: Path) -> dict[str, ProfileInfo]:
    aws_config.write_text(CONFIG)
    return {profile.name: profile for profile in list_profiles()}


def test_profiles_are_listed_with_details(profiles: dict[str, ProfileInfo]) -> None:  # CTX-01
    assert sorted(profiles) == ["chained", "console", "dev-admin", "legacy-sso", "static"]
    dev = profiles["dev-admin"]
    assert dev.kind is ProfileKind.SSO
    assert (dev.sso_session, dev.account_id, dev.role_name) == (
        "company-main",
        "123456789012",
        "AdministratorAccess",
    )
    assert dev.region == "ap-northeast-1"


def test_profile_kinds(profiles: dict[str, ProfileInfo]) -> None:  # CTX-01
    assert profiles["legacy-sso"].kind is ProfileKind.SSO
    assert profiles["legacy-sso"].sso_session is None
    assert profiles["console"].kind is ProfileKind.LOGIN
    assert profiles["static"].kind is ProfileKind.OTHER


def test_source_profile_decides_the_kind(profiles: dict[str, ProfileInfo]) -> None:  # CTX-01
    chained = profiles["chained"]
    assert chained.kind is ProfileKind.SSO
    assert chained.sso_session == "company-main"
    assert (chained.account_id, chained.role_name) == ("111122223333", "Deployer")


def test_find_profile(profiles: dict[str, ProfileInfo]) -> None:
    assert find_profile("static").name == "static"
    with pytest.raises(CredentialsError, match="profile not found"):
        find_profile("nope")


def test_login_commands(profiles: dict[str, ProfileInfo]) -> None:  # CTX-06, CTX-07
    settings = Settings.model_validate(
        {"sso_sessions": {"company-main": {"browser": "my-browser"}}}
    )
    sso = login_command(profiles["dev-admin"], settings)
    assert sso is not None
    assert sso.argv == ("aws", "sso", "login", "--profile", "dev-admin")
    assert sso.env == {"BROWSER": "my-browser"}

    chained = login_command(profiles["chained"], settings)
    assert chained is not None and chained.env == {"BROWSER": "my-browser"}
    assert chained.argv[-1] == "chained"

    legacy = login_command(profiles["legacy-sso"], settings)
    assert legacy is not None and legacy.env == {}

    console = login_command(profiles["console"], settings)
    assert console is not None and console.argv == ("aws", "login", "--profile", "console")

    assert login_command(profiles["static"], settings) is None


def _client_error(code: str, operation: str = "DescribeVpcs") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "nope"}}, operation)


@pytest.mark.parametrize(
    "exc",
    [
        UnauthorizedSSOTokenError(),
        SSOTokenLoadError(error_msg="no token"),
        TokenRetrievalError(provider="sso", error_msg="expired"),
        _client_error("ExpiredToken"),
        _client_error("ExpiredTokenException"),
        _client_error("RequestExpired"),
    ],
)
def test_expired_sessions_are_recognised(exc: Exception) -> None:  # CTX-06
    assert isinstance(map_exception(exc, service="ec2"), AuthExpiredError)


@pytest.mark.parametrize("code", ["AccessDenied", "AccessDeniedException", "UnauthorizedOperation"])
def test_access_denied_names_the_action(code: str) -> None:  # RES-07
    mapped = map_exception(_client_error(code), service="ec2")
    assert isinstance(mapped, AccessDeniedError)
    assert mapped.action == "ec2:DescribeVpcs"


def test_other_errors() -> None:
    assert isinstance(map_exception(NoCredentialsError()), CredentialsError)
    assert isinstance(map_exception(ProfileNotFound(profile="x")), CredentialsError)
    throttled = map_exception(_client_error("Throttling"))
    assert isinstance(throttled, AwsApiError) and throttled.code == "Throttling"
    assert isinstance(map_exception(EndpointConnectionError(endpoint_url="https://x")), AwsApiError)
    assert isinstance(map_exception(RuntimeError("boom")), AwsApiError)
    already = AuthExpiredError("x")
    assert map_exception(already) is already


@mock_aws
def test_connect_identifies_the_caller(profiles: dict[str, ProfileInfo]) -> None:  # CTX-04, CTX-11
    settings = Settings.model_validate(
        {
            "accounts": {"123456789012": {"name": "dev"}},
            "profile_rules": [{"match": "sta*", "protected": True, "read_only": True}],
        }
    )
    clients, context = connect(profiles["static"], "ap-northeast-1", settings)
    assert context.profile == "static"
    assert context.region == "ap-northeast-1" == clients.region
    assert context.account_id == "123456789012"  # moto's account
    assert context.caller_arn.startswith("arn:aws:")
    assert context.account_text == "dev (123456789012)"
    assert context.protected and context.read_only


@mock_aws
def test_connect_read_only_flag_and_no_rule(profiles: dict[str, ProfileInfo]) -> None:  # CTX-04
    _, context = connect(profiles["static"], "us-east-1", Settings(), read_only=True)
    assert context.read_only and not context.protected
    assert context.account_name is None


class _NameClients:
    """Answers with the given account name and alias; None means not permitted."""

    def __init__(self, name: str | None, alias: str | None) -> None:
        self._name, self._alias = name, alias

    def client(self, _service: str) -> _NameClients:
        return self

    def get_account_information(self) -> dict[str, str]:
        if self._name is None:
            raise RuntimeError("denied")
        return {"AccountName": self._name}

    def list_account_aliases(self) -> dict[str, list[str]]:
        if self._alias is None:
            raise RuntimeError("denied")
        return {"AccountAliases": [self._alias]}


@pytest.mark.parametrize(
    ("name", "alias", "expected"),
    [("dev", "dev-alias", "dev"), (None, "dev-alias", "dev-alias"), (None, None, None)],
)
def test_account_name_falls_back_to_the_alias(
    name: str | None, alias: str | None, expected: str | None
) -> None:  # CTX-11
    assert _registered_name(cast(ClientFactory, _NameClients(name, alias))) == expected


@pytest.mark.parametrize(
    ("arn", "label"),
    [
        (
            "arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_my-admin_0123456789abcdef/alice",
            "my-admin/alice",
        ),
        ("arn:aws:sts::123456789012:assumed-role/Deploy/ci", "Deploy/ci"),
        ("arn:aws:sts::123456789012:assumed-role/Deploy/botocore-session-1700000000", "Deploy"),
        ("arn:aws:iam::123456789012:user/team/alice", "alice"),
        ("arn:aws:iam::123456789012:root", "root"),
        ("", "my-profile"),
    ],
)
def test_caller_label(arn: str, label: str) -> None:  # CTX-05
    assert AwsContext("my-profile", "us-east-1", "123456789012", arn).caller_label == label


def test_connect_with_unknown_profile_fails() -> None:  # CTX-04
    with pytest.raises(CredentialsError):
        connect(ProfileInfo("ghost", ProfileKind.OTHER), "us-east-1", Settings())


@mock_aws
def test_regions_put_favorites_first(profiles: dict[str, ProfileInfo]) -> None:  # CTX-02
    regions = list_regions(profiles["static"], ["us-west-2", "ap-northeast-1"])
    assert regions[:2] == ["us-west-2", "ap-northeast-1"]
    assert "eu-west-1" in regions
    assert len(regions) == len(set(regions))


@mock_aws
def test_regions_start_with_the_profile_region(profiles: dict[str, ProfileInfo]) -> None:  # CTX-02
    assert list_regions(profiles["dev-admin"], ["us-west-2"])[:2] == ["ap-northeast-1", "us-west-2"]


def test_regions_fall_back_to_static_list(
    profiles: dict[str, ProfileInfo], monkeypatch: pytest.MonkeyPatch
) -> None:  # CTX-02
    def fail(*_args: object, **_kwargs: object) -> None:
        raise UnauthorizedSSOTokenError()

    monkeypatch.setattr("botocore.client.BaseClient._make_api_call", fail)
    regions = list_regions(profiles["static"], [])
    assert "ap-northeast-1" in regions and "us-east-1" in regions
