"""Repeating a change on a state that it was not made for (docs/specs/04-mutation.md §3.8)."""

from collections.abc import Mapping, Sequence
from typing import Any

from aws_ops_pane.core.mutator import Spec

type Data = Mapping[str, Any]


def repeat_change(
    spec: type[Spec], before: Data, wanted: Data, current: Data
) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """``current`` with what differs between ``before`` and ``wanted``, and nothing else.

    All three are dumped specs without None. The second value names, by field, the list items
    that the change edited but that ``current`` does not have. They are left out: editing the
    description of a rule must not open a port elsewhere.
    """
    data = dict(current)
    left_out = {}
    for name in dict.fromkeys((*before, *wanted)):
        old, new, now = before.get(name), wanted.get(name), current.get(name)
        if old == new:
            continue
        info = spec.field_info(name)
        if info is not None and info.item_key and now is not None:
            data[name], missing = _items(info.item_key, old or [], new or [], now)
            if missing:
                left_out[name] = missing
        elif name in spec.mapping_fields() and now is not None:
            data[name] = _mapping(old or {}, new or {}, now)
        elif new is None:
            data.pop(name, None)
        else:
            data[name] = new
    return data, left_out


def _mapping(old: Data, new: Data, now: Data) -> dict[str, Any]:
    kept = {key: value for key, value in now.items() if key in new or key not in old}
    return {**kept, **{key: value for key, value in new.items() if old.get(key) != value}}


def _items(
    key: tuple[str, ...], old: Sequence[Data], new: Sequence[Data], now: Sequence[Data]
) -> tuple[list[Data], list[str]]:
    def by_key(items: Sequence[Data]) -> dict[tuple[Any, ...], Data]:
        return {tuple(item.get(part) for part in key): item for item in items}

    before, wanted, result = by_key(old), by_key(new), by_key(now)
    missing = []
    for found in before.keys() - wanted.keys():
        result.pop(found, None)
    for found, item in wanted.items():
        if found not in before:
            result[found] = {**result.get(found, {}), **item}
        elif item != before[found]:
            if found not in result:
                missing.append(" ".join(str(part) for part in found if part is not None))
                continue
            gone = before[found].keys() - item.keys()
            edited = {name: item[name] for name in item if item[name] != before[found].get(name)}
            rest = {name: value for name, value in result[found].items() if name not in gone}
            result[found] = {**rest, **edited}
    return list(result.values()), missing
