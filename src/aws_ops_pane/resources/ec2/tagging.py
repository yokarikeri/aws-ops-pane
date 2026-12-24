"""Tags of EC2 resources (CAT-05)."""

from collections.abc import Mapping, Sequence

from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.mutator import Operation
from aws_ops_pane.resources.tags import OnlyTagsMutator, TagsMutator, TagsSpec, tag_list


class Ec2TagApi[S: TagsSpec](TagsMutator[S]):
    def set_tags(self, res: Resource, tags: Mapping[str, str], summary: str) -> Operation:
        params = {"Resources": [res.key.id], "Tags": tag_list(tags)}
        return Operation("ec2", "CreateTags", params, summary)

    def remove_tags(self, res: Resource, keys: Sequence[str], summary: str) -> Operation:
        # Without a value, a tag is deleted whatever its value is.
        params = {"Resources": [res.key.id], "Tags": [{"Key": key} for key in keys]}
        return Operation("ec2", "DeleteTags", params, summary)


class Ec2TagsMutator(Ec2TagApi[TagsSpec], OnlyTagsMutator):
    """Tags are all that can be edited."""
