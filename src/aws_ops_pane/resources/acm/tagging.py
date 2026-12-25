"""Tags of ACM certificates (CAT-05)."""

from collections.abc import Mapping, Sequence

from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.mutator import Operation
from aws_ops_pane.resources.tags import OnlyTagsMutator, tag_list


class CertificateTagsMutator(OnlyTagsMutator):
    def set_tags(self, res: Resource, tags: Mapping[str, str], summary: str) -> Operation:
        params = {"CertificateArn": res.key.id, "Tags": tag_list(tags)}
        return Operation("acm", "AddTagsToCertificate", params, summary)

    def remove_tags(self, res: Resource, keys: Sequence[str], summary: str) -> Operation:
        # Without a value, a tag is removed whatever its value is.
        params = {"CertificateArn": res.key.id, "Tags": [{"Key": key} for key in keys]}
        return Operation("acm", "RemoveTagsFromCertificate", params, summary)
