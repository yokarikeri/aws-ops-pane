from collections.abc import Callable, Iterator
from typing import Any

import boto3
import pytest
from botocore.client import BaseClient
from botocore.exceptions import ClientError
from moto import mock_aws

from tests.conftest import TEST_REGION


@pytest.fixture
def ec2() -> Iterator[Any]:
    with mock_aws():
        yield boto3.client("ec2", region_name=TEST_REGION)


@pytest.fixture
def deny(monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    """Make one API operation fail for lack of permission; the others go to moto."""

    def apply(denied: str) -> None:
        original: Any = getattr(BaseClient, "_make_api_call")  # noqa: B009  (private)

        def call(self: Any, operation_name: str, api_params: Any) -> Any:
            if operation_name == denied:
                raise ClientError(
                    {"Error": {"Code": "UnauthorizedOperation", "Message": "not allowed"}},
                    operation_name,
                )
            return original(self, operation_name, api_params)

        monkeypatch.setattr(BaseClient, "_make_api_call", call)

    return apply
