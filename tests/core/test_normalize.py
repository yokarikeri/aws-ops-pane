"""Normalized JSON and fingerprints (RES-11)."""

import json
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.normalize import fingerprint, normalized, normalized_json
from tests.helpers import FakeAdapter, make_resource


class Adapter(FakeAdapter):
    type_id = "t.thing"
    volatile_paths = ("Seen", "Items[].Seen", "Missing[].Seen")
    set_like_paths = ("Items", "Items[].Names")


def thing(raw: dict[str, Any], tags: dict[str, str] | None = None) -> Resource:
    res = make_resource("t.thing", "x", raw)
    res.tags = tags or {}
    return res


def test_document_shape() -> None:
    res = thing({"B": 1, "A": None, "Tags": [{"Key": "k", "Value": "v"}]}, {"名前": "値"})
    text = normalized_json(Adapter(), res)
    assert json.loads(text) == {
        "id": "x",
        "properties": {"A": None, "B": 1},
        "tags": {"名前": "値"},
        "type": "t.thing",
    }
    assert "名前" in text and text.endswith("}\n")
    assert text.index('"A"') < text.index('"B"')


def test_order_and_volatile_parts_do_not_matter() -> None:
    one = thing({"Seen": 1, "Items": [{"Names": ["b", "a"], "Seen": 1}, {"Names": ["c"]}]})
    two = thing({"Items": [{"Names": ["c"], "Seen": 9}, {"Names": ["a", "b"]}]})
    assert normalized_json(Adapter(), one) == normalized_json(Adapter(), two)
    assert fingerprint(Adapter(), one) == fingerprint(Adapter(), two)
    assert fingerprint(Adapter(), one).startswith("sha256:")


def test_the_resource_is_not_modified() -> None:
    raw = {"Seen": 1, "Items": [{"Names": ["b", "a"]}]}
    normalized(Adapter(), thing(raw))
    assert raw == {"Seen": 1, "Items": [{"Names": ["b", "a"]}]}


def test_other_changes_matter() -> None:
    base = fingerprint(Adapter(), thing({"Order": [1, 2]}, {"a": "1"}))
    assert base != fingerprint(Adapter(), thing({"Order": [2, 1]}, {"a": "1"}))
    assert base != fingerprint(Adapter(), thing({"Order": [1, 2]}, {"a": "2"}))


def test_datetimes_are_utc() -> None:
    tokyo = timezone(timedelta(hours=9))
    res = thing({"At": datetime(2026, 11, 16, 11, 15, tzinfo=tokyo)})
    assert normalized(Adapter(), res)["properties"]["At"] == "2026-11-16T02:15:00Z"
    same = thing({"At": datetime(2026, 11, 16, 2, 15, tzinfo=UTC)})
    assert fingerprint(Adapter(), res) == fingerprint(Adapter(), same)


@pytest.mark.parametrize("value", [b"x", {1, 2}, datetime(2026, 1, 1)])
def test_unknown_values_are_rejected(value: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        normalized_json(Adapter(), thing({"X": value}))
