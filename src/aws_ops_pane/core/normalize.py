"""Normalized JSON and state fingerprints (docs/specs/02-resource-graph.md §3.7, RES-11)."""

import hashlib
import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from aws_ops_pane.core.adapter import ResourceAdapter
from aws_ops_pane.core.model import Resource, ResourceKey

_TAG_FIELDS = frozenset({"Tags", "TagSet"})
"""Replaced by ``Resource.tags``: some APIs do not return the tags with the resource."""


def _plain(value: Any) -> Any:
    """A deep copy made of JSON types only."""
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError(f"naive datetime in a snapshot: {value}")
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if value is None or isinstance(value, str | int | float | bool):
        return value
    raise TypeError(f"cannot normalize {type(value).__name__}")


def _parents(root: Any, path: str) -> Iterable[tuple[dict[str, Any], str]]:
    """Every (mapping, key) that ``path`` leads to. ``Items[].Name`` looks into each element."""
    *steps, last = path.split(".")
    found = [root]
    for step in steps:
        name = step.removesuffix("[]")
        values = [node.get(name) for node in found if isinstance(node, dict)]
        if step.endswith("[]"):
            found = [item for value in values if isinstance(value, list) for item in value]
        else:
            found = values
    return [(node, last) for node in found if isinstance(node, dict) and last in node]


def _sort_key(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def normalized(adapter: ResourceAdapter, res: Resource) -> dict[str, Any]:
    """The state of ``res`` without what changes by itself, in a stable order."""
    properties: dict[str, Any] = _plain(adapter.snapshot(res))
    for path in adapter.volatile_paths:
        for node, key in _parents(properties, path):
            del node[key]
    # Inner lists first: the order of the outer one depends on their contents.
    for path in sorted(adapter.set_like_paths, key=lambda item: item.count("."), reverse=True):
        for node, key in _parents(properties, path):
            if isinstance(node[key], list):
                node[key].sort(key=_sort_key)
    return {
        "type": res.key.type_id,
        "id": res.key.id,
        "tags": dict(res.tags),
        "properties": {key: item for key, item in properties.items() if key not in _TAG_FIELDS},
    }


def normalized_json(adapter: ResourceAdapter, res: Resource) -> str:
    document = normalized(adapter, res)
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def restored(adapter: ResourceAdapter, document: Mapping[str, Any], when: datetime) -> Resource:
    """The resource behind a normalized state, without what normalization dropped."""
    tags = dict(document["tags"])
    return Resource(
        key=ResourceKey(document["type"], document["id"]),
        raw=adapter.raw_from_snapshot(dict(document["properties"])),
        name=tags.get("Name"),
        arn=None,
        tags=tags,
        fetched_at=when,
    )


def fingerprint(adapter: ResourceAdapter, res: Resource) -> str:
    """``sha256:<hex>`` of the normalized state."""
    digest = hashlib.sha256(normalized_json(adapter, res).encode()).hexdigest()
    return f"sha256:{digest}"
