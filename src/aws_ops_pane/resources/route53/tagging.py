"""Tags of Route 53 hosted zones (CAT-05)."""

from collections.abc import Mapping, Sequence

from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.mutator import Operation
from aws_ops_pane.resources.tags import OnlyTagsMutator, tag_list

RESOURCE_TYPE = "hostedzone"


class HostedZoneTagsMutator(OnlyTagsMutator):
    def set_tags(self, res: Resource, tags: Mapping[str, str], summary: str) -> Operation:
        return self._change(res, {"AddTags": tag_list(tags)}, summary)

    def remove_tags(self, res: Resource, keys: Sequence[str], summary: str) -> Operation:
        return self._change(res, {"RemoveTagKeys": list(keys)}, summary)

    def _change(self, res: Resource, change: Mapping[str, object], summary: str) -> Operation:
        params = {"ResourceType": RESOURCE_TYPE, "ResourceId": res.key.id, **change}
        return Operation("route53", "ChangeTagsForResource", params, summary)
