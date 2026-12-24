"""Tags of IAM roles (CAT-05)."""

from collections.abc import Mapping, Sequence

from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.mutator import Issue, Operation
from aws_ops_pane.resources.tags import OnlyTagsMutator, TagsSpec, tag_list


class RoleTagsMutator(OnlyTagsMutator):
    """IAM preserves the case of tag keys but does not distinguish it."""

    def set_tags(self, res: Resource, tags: Mapping[str, str], summary: str) -> Operation:
        params = {"RoleName": res.key.id, "Tags": tag_list(tags)}
        return Operation("iam", "TagRole", params, summary)

    def remove_tags(self, res: Resource, keys: Sequence[str], summary: str) -> Operation:
        params = {"RoleName": res.key.id, "TagKeys": list(keys)}
        return Operation("iam", "UntagRole", params, summary)

    def validate(self, old: TagsSpec, new: TagsSpec, graph: ResourceGraph) -> Sequence[Issue]:
        seen: set[str] = set()
        issues = []
        for key in new.tags:
            if key.casefold() in seen:
                message = t("mutation.tags.case", key=key)
                issues.append(Issue("error", message, ("tags", key)))
            seen.add(key.casefold())
        return issues

    def tag_operations(self, res: Resource, old: TagsSpec, new: TagsSpec) -> list[Operation]:
        operations = super().tag_operations(res, old, new)
        removed = {key.casefold() for key in old.tags if key not in new.tags}
        renamed = any(key.casefold() in removed for key in new.tags)
        if renamed and operations[0].api == "TagRole":
            operations.reverse()  # removing "Name" afterwards would remove the new "name"
        return operations
