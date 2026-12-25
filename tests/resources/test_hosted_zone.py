"""Route 53 hosted zones (CAT-07)."""

from typing import Any

import boto3
import pytest

from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.fetcher import enrich
from aws_ops_pane.core.graph import LoadState, ResourceGraph
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.normalize import fingerprint
from aws_ops_pane.core.registry import registry
from aws_ops_pane.resources.route53 import hosted_zone
from tests.conftest import TEST_REGION
from tests.resources.helpers import CONTEXT, cell, load

TYPE = "route53.hosted-zone"


def _create(name: str, **params: Any) -> ResourceKey:
    client = boto3.client("route53")
    zone = client.create_hosted_zone(Name=name, CallerReference=name, **params)["HostedZone"]
    return ResourceKey(TYPE, zone["Id"].removeprefix("/hostedzone/"))


def _add_records(key: ResourceKey, *records: dict[str, Any]) -> None:
    changes = [{"Action": "CREATE", "ResourceRecordSet": record} for record in records]
    boto3.client("route53").change_resource_record_sets(
        HostedZoneId=key.id, ChangeBatch={"Changes": changes}
    )


def _details(key: ResourceKey) -> tuple[ResourceGraph, Resource, dict[str, object]]:
    graph = load()
    adapter, res = registry.get(TYPE), graph.get(key)
    assert adapter is not None and res is not None
    assert adapter.detail_tables(res, graph) == ()
    res.extra = enrich(adapter, ClientFactory(None, TEST_REGION), CONTEXT, res)
    shown = {field.key: field.evaluate(res, graph) for field in adapter.detail_fields(res)}
    return graph, res, shown


@pytest.mark.usefixtures("ec2")
def test_zones_with_their_tags() -> None:  # CAT-07
    keys = [_create(f"zone-{index}.example.com") for index in range(11)]  # two batches of tags
    client = boto3.client("route53")
    for key in keys:
        client.change_tags_for_resource(
            ResourceType="hostedzone", ResourceId=key.id, AddTags=[{"Key": "zone", "Value": key.id}]
        )
    graph = load()
    for index, key in enumerate(keys):
        assert cell(graph, key, "name") == f"zone-{index}.example.com"
        assert cell(graph, key, "tags") == [f"zone={key.id}"]
        assert cell(graph, key, "private") is False
        res = graph.get(key)
        assert res is not None and res.arn == f"arn:aws:route53:::hostedzone/{key.id}"


@pytest.mark.usefixtures("ec2")
def test_records() -> None:  # CAT-07, RES-09
    key = _create("example.com")
    address = {"Type": "A", "TTL": 60, "ResourceRecords": [{"Value": "192.0.2.1"}]}
    alias = {
        "HostedZoneId": "Z1",
        "DNSName": "web.elb.amazonaws.com.",
        "EvaluateTargetHealth": False,
    }
    _add_records(
        key,
        {"Name": "app.example.com", **address, "SetIdentifier": "blue", "Weight": 10},
        {"Name": "www.example.com", "Type": "A", "AliasTarget": alias},
    )
    graph, res, shown = _details(key)
    assert shown["name_servers"]
    assert "records_shown" not in shown
    adapter = registry.get(TYPE)
    assert adapter is not None
    (table,) = adapter.detail_tables(res, graph)
    assert ("app.example.com", "A", "weight 10 (blue)", "60", "192.0.2.1") in table.rows
    assert ("www.example.com", "A", "", "", "alias: web.elb.amazonaws.com") in table.rows

    before = fingerprint(adapter, res)
    res.raw["ResourceRecordSetCount"] += 1
    assert fingerprint(adapter, res) == before


@pytest.mark.usefixtures("ec2")
def test_a_large_zone_is_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:  # CAT-07
    monkeypatch.setattr(hosted_zone, "MAX_RECORDS", 3)
    key = _create("example.com")
    value = {"Type": "A", "TTL": 60, "ResourceRecords": [{"Value": "192.0.2.1"}]}
    _add_records(key, *({"Name": f"h{index}.example.com", **value} for index in range(5)))
    _, res, shown = _details(key)
    assert len(res.extra["Records"]) == 3
    assert shown["records_shown"] == f"3 of {res.raw['ResourceRecordSetCount']}"


def test_private_zone_names_its_vpcs(ec2: Any) -> None:  # CAT-07
    vpc = ec2.create_vpc(CidrBlock="10.0.0.0/16")["Vpc"]["VpcId"]
    ec2.create_tags(Resources=[vpc], Tags=[{"Key": "Name", "Value": "main"}])
    key = _create(
        "corp.example.com",
        VPC={"VPCId": vpc, "VPCRegion": TEST_REGION},
        HostedZoneConfig={"PrivateZone": True, "Comment": "internal"},
    )
    graph, _, shown = _details(key)
    assert cell(graph, key, "private") is True
    assert cell(graph, key, "comment") == "internal"
    assert shown["vpcs"] == [f"main ({TEST_REGION})"]


@pytest.mark.parametrize(
    ("record", "text"),
    [
        ({}, ""),
        ({"SetIdentifier": "a", "Weight": 0}, "weight 0 (a)"),
        ({"SetIdentifier": "a", "Region": "eu-west-1"}, "latency eu-west-1 (a)"),
        ({"SetIdentifier": "a", "Failover": "PRIMARY"}, "failover PRIMARY (a)"),
        ({"SetIdentifier": "a", "GeoLocation": {"CountryCode": "*"}}, "geolocation * (a)"),
        ({"SetIdentifier": "a", "GeoProximityLocation": {"Bias": 1}}, "geoproximity (a)"),
        ({"SetIdentifier": "a", "CidrRoutingConfig": {"LocationName": "x"}}, "cidr (a)"),
        ({"SetIdentifier": "a", "MultiValueAnswer": True}, "multivalue (a)"),
    ],
)
def test_routing(record: dict[str, Any], text: str) -> None:  # CAT-07
    row = hosted_zone._row({"Name": "\\052.example.com.", "Type": "A", **record})
    assert row[0] == "*.example.com" and row[2] == text


@pytest.mark.usefixtures("ec2")
def test_empty_and_denied(deny: Any) -> None:  # RES-07
    graph = load()
    assert graph.resources(TYPE) == ()
    assert graph.status(TYPE).state is LoadState.OK
    deny("ListHostedZones")
    assert load().status(TYPE).message == "Access denied: route53:ListHostedZones"
