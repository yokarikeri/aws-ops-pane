"""Repeating only what a change changed (MUT-16)."""

from typing import Any

from aws_ops_pane.core.change import repeat_change
from aws_ops_pane.resources.ec2.association import ElasticIpSpec
from aws_ops_pane.resources.ec2.rules import SecurityGroupSpec

HTTP = {"protocol": "tcp", "ports": "80", "source": "10.80.0.0/16"}
HTTPS = {**HTTP, "ports": "443"}


def repeat(before: Any, wanted: Any, current: Any) -> Any:
    return repeat_change(SecurityGroupSpec, before, wanted, current)


def test_added_rule_leaves_descriptions_and_tags_alone() -> None:
    before = {"ingress": [HTTP], "tags": {"aop-test": "1"}}
    wanted = {"ingress": [HTTP, HTTPS], "tags": {"aop-test": "1"}}
    described = {**HTTP, "description": "from the VPC"}
    current = {"ingress": [described], "tags": {"Name": "alb"}}
    data, left_out = repeat(before, wanted, current)
    assert data == {"ingress": [described, HTTPS], "tags": {"Name": "alb"}} and not left_out
    # Already there: nothing to do, whatever its description says.
    current = {"ingress": [described, {**HTTPS, "description": "mine"}], "tags": {}}
    assert repeat(before, wanted, current)[0] == current


def test_removed_and_edited_items() -> None:
    edited = {**HTTP, "description": "new"}
    old = {**HTTP, "description": "old"}
    assert repeat({"ingress": [HTTP, HTTPS]}, {"ingress": [HTTP]}, {"ingress": [HTTPS]}) == (
        {"ingress": []},
        {},
    )
    assert repeat({"ingress": [old]}, {"ingress": [edited]}, {"ingress": [HTTP]})[0] == {
        "ingress": [edited]
    }
    assert repeat({"ingress": [old]}, {"ingress": [HTTP]}, {"ingress": [old]})[0] == {
        "ingress": [HTTP]
    }
    # A new description must not open a port where the rule does not exist.
    data, left_out = repeat({"ingress": [old]}, {"ingress": [edited]}, {"ingress": [HTTPS]})
    assert data == {"ingress": [HTTPS]}
    assert left_out == {"ingress": ["tcp 80 10.80.0.0/16"]}


def test_tags_by_key() -> None:
    before = {"tags": {"a": "1", "b": "1", "c": "1"}}
    wanted = {"tags": {"a": "2", "c": "1", "d": "1"}}
    current = {"tags": {"b": "9", "c": "9", "e": "9"}}
    assert repeat(before, wanted, current)[0] == {"tags": {"a": "2", "c": "9", "d": "1", "e": "9"}}


def test_single_values_are_replaced() -> None:
    before = {"public_ip": "192.0.2.1", "associated_with": "eni-1", "tags": {}}
    wanted = {**before, "associated_with": ""}
    current = {"public_ip": "192.0.2.2", "associated_with": "eni-2", "tags": {"a": "1"}}
    data, _ = repeat_change(ElasticIpSpec, before, wanted, current)
    assert data == {**current, "associated_with": ""}
