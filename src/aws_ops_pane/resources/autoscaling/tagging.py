"""Tags of Auto Scaling groups (CAT-05)."""

from collections.abc import Mapping, Sequence
from typing import Any

from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.mutator import Operation
from aws_ops_pane.resources.tags import OnlyTagsMutator


def propagated_keys(res: Resource) -> list[str]:
    """The keys of the tags that new instances get, too."""
    return sorted(
        str(tag["Key"]) for tag in res.raw.get("Tags") or [] if tag.get("PropagateAtLaunch")
    )


def _tag(res: Resource, key: str, **rest: Any) -> dict[str, Any]:
    return {"ResourceId": res.key.id, "ResourceType": "auto-scaling-group", "Key": key, **rest}


class GroupTagsMutator(OnlyTagsMutator):
    """Whether a tag propagates to new instances is kept. A new tag does not."""

    def notes(self, res: Resource) -> Mapping[str, Sequence[str]]:
        lines = [*super().notes(res).get("tags", ()), t("spec.autoscaling.group.new_tags")]
        if keys := propagated_keys(res):
            lines += [t("spec.autoscaling.group.propagated"), *(f"  {key}" for key in keys)]
        return {"tags": lines}

    def set_tags(self, res: Resource, tags: Mapping[str, str], summary: str) -> Operation:
        propagated = propagated_keys(res)
        items = [
            _tag(res, key, Value=value, PropagateAtLaunch=key in propagated)
            for key, value in tags.items()
        ]
        return Operation("autoscaling", "CreateOrUpdateTags", {"Tags": items}, summary)

    def remove_tags(self, res: Resource, keys: Sequence[str], summary: str) -> Operation:
        params = {"Tags": [_tag(res, key) for key in keys]}
        return Operation("autoscaling", "DeleteTags", params, summary)
