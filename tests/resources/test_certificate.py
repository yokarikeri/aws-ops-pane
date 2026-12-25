"""ACM certificates (CAT-07)."""

from typing import Any

import boto3
import pytest

from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.fetcher import enrich
from aws_ops_pane.core.graph import LoadState, ResourceGraph
from aws_ops_pane.core.model import ResourceKey
from aws_ops_pane.core.registry import registry
from aws_ops_pane.resources.acm import certificate
from tests.conftest import TEST_REGION
from tests.helpers import make_resource
from tests.resources.helpers import CONTEXT, cell, load

TYPE = "acm.certificate"


def _request(**params: Any) -> ResourceKey:
    client = boto3.client("acm", region_name=TEST_REGION)
    arn = client.request_certificate(
        DomainName="www.example.com",
        ValidationMethod="DNS",
        Tags=[{"Key": "team", "Value": "web"}],
        **params,
    )["CertificateArn"]
    return ResourceKey(TYPE, arn)


@pytest.mark.usefixtures("ec2")
def test_list() -> None:  # CAT-07
    key = _request()
    graph = load()
    assert [res.key for res in graph.resources(TYPE)] == [key]
    for column, expected in {
        "name": "www.example.com",
        "status": "PENDING_VALIDATION",
        "in_use": False,
        "key_algorithm": "RSA_2048",
    }.items():
        assert cell(graph, key, column) == expected, column


def test_keys_of_every_type_are_asked_for() -> None:  # CAT-07
    """Otherwise ACM leaves out elliptic curves and long RSA keys. moto returns them anyway."""
    model = boto3.client("acm", region_name=TEST_REGION).meta.service_model
    assert set(certificate._KEY_TYPES) == set(model.shape_for("KeyAlgorithm").enum)


@pytest.mark.usefixtures("ec2")
def test_details() -> None:  # CAT-07, RES-09
    key = _request(SubjectAlternativeNames=["www.example.com", "example.com"])
    graph = load()
    adapter, res = registry.get(TYPE), graph.get(key)
    assert adapter is not None and res is not None
    assert "tags" not in {field.key for field in adapter.detail_fields(res)}
    assert adapter.detail_tables(res, graph) == ()

    res.extra = enrich(adapter, ClientFactory(None, TEST_REGION), CONTEXT, res)
    shown = {field.key: field.evaluate(res, graph) for field in adapter.detail_fields(res)}
    # moto returns the names in random order
    assert shown["all_domains"] in (
        ["example.com", "www.example.com"],
        ["www.example.com", "example.com"],
    )
    assert shown["tags"] == ["team=web"]
    (table,) = adapter.detail_tables(res, graph)
    rows = sorted(row[:2] for row in table.rows)
    assert rows == [("example.com", "DNS"), ("www.example.com", "DNS")]
    assert " CNAME " in table.rows[0][3]


def test_listener_leads_to_its_certificate() -> None:  # CAT-07
    arn = f"arn:aws:acm:{TEST_REGION}:123456789012:certificate/1"
    other = "arn:aws:iam::123456789012:server-certificate/old"
    graph = ResourceGraph()
    listeners = [
        make_resource("elbv2.listener", rid, {"Certificates": [{"CertificateArn": value}]})
        for rid, value in (("l-1", arn), ("l-2", other))
    ]
    graph.add("elbv2.listener", listeners)
    graph.add(TYPE, [make_resource(TYPE, arn, name="www.example.com")])
    graph.link(registry.relations_for)
    assert cell(graph, listeners[0].key, "certificates") == "www.example.com"
    assert cell(graph, listeners[1].key, "certificates") == other  # not one of ACM
    (ref,) = graph.refs(ResourceKey(TYPE, arn))["listeners"]
    assert ref.key == listeners[0].key


@pytest.mark.usefixtures("ec2")
def test_empty_and_denied(deny: Any) -> None:  # RES-07
    graph = load()
    assert graph.resources(TYPE) == ()
    assert graph.status(TYPE).state is LoadState.OK
    deny("ListCertificates")
    assert load().status(TYPE).message == "Access denied: acm:ListCertificates"
