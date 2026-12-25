"""ARNs of EC2 resources, which the API mostly leaves out (TUI-10)."""

from typing import Any

import pytest

from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.context import AwsContext
from aws_ops_pane.aws.fetcher import AwsFetchContext
from aws_ops_pane.resources.ec2.common import ec2_resource
from tests.resources.helpers import load


@pytest.mark.parametrize(
    ("type_id", "raw", "arn"),
    [
        ("ec2.volume", {}, "arn:aws-cn:ec2:cn-north-1:123456789012:volume/x-1"),
        (
            "ec2.subnet",  # shared from another account
            {"OwnerId": "210987654321"},
            "arn:aws-cn:ec2:cn-north-1:210987654321:subnet/x-1",
        ),
        ("ec2.nat-gateway", {}, "arn:aws-cn:ec2:cn-north-1:123456789012:natgateway/x-1"),
        ("ec2.image", {"OwnerId": "210987654321"}, "arn:aws-cn:ec2:cn-north-1::image/x-1"),
    ],
)
def test_arn_is_built(type_id: str, raw: dict[str, Any], arn: str) -> None:
    caller = "arn:aws-cn:iam::123456789012:user/test"
    context = AwsContext("test", "cn-north-1", "123456789012", caller)
    ctx = AwsFetchContext(ClientFactory(None, "cn-north-1"), context, {})
    assert ec2_resource(ctx, type_id, "Id", {"Id": "x-1", **raw}).arn == arn


@pytest.mark.usefixtures("ec2")
def test_arn_equals_the_one_aws_returns() -> None:
    subnets = load().resources("ec2.subnet")
    assert subnets
    for res in subnets:
        assert res.arn == res.raw["SubnetArn"]
