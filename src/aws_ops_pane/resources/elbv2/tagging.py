"""Tags of Elastic Load Balancing v2 resources (CAT-05)."""

from collections.abc import Mapping, Sequence

from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.mutator import Operation
from aws_ops_pane.resources.tags import OnlyTagsMutator, TagsMutator, TagsSpec, tag_list


class ElbTagApi[S: TagsSpec](TagsMutator[S]):
    def set_tags(self, res: Resource, tags: Mapping[str, str], summary: str) -> Operation:
        params = {"ResourceArns": [res.key.id], "Tags": tag_list(tags)}
        return Operation("elbv2", "AddTags", params, summary)

    def remove_tags(self, res: Resource, keys: Sequence[str], summary: str) -> Operation:
        params = {"ResourceArns": [res.key.id], "TagKeys": list(keys)}
        return Operation("elbv2", "RemoveTags", params, summary)


class ElbTagsMutator(ElbTagApi[TagsSpec], OnlyTagsMutator):
    """Tags are all that can be edited."""
