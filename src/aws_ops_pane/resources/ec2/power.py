"""Starting, stopping and rebooting instances (CAT-05, MUT-15)."""

from collections.abc import Sequence

from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.mutator import UPDATE, Issue, Operation, Plan
from aws_ops_pane.resources.ec2.tagging import Ec2TagsMutator
from aws_ops_pane.resources.tags import TagsSpec

_CALLS = {
    # action: (API, state it needs, states that show it)
    "start": ("StartInstances", "stopped", ("pending", "running")),
    "stop": ("StopInstances", "running", ("stopping", "stopped")),
    "reboot": ("RebootInstances", "running", ("running",)),
}
_AUTO_SCALING = "aws:autoscaling:groupName"


def _state(res: Resource) -> str:
    return str((res.raw.get("State") or {}).get("Name", "?"))


class InstanceMutator(Ec2TagsMutator):
    """Tags, and the power switch."""

    actions = frozenset({UPDATE, *_CALLS})

    def check(self, action: str, current: Resource, graph: ResourceGraph) -> Sequence[Issue]:
        _api, needed, _shown = _CALLS[action]
        state = _state(current)
        if state != needed:
            return [Issue("error", t("mutation.instance.state", state=state, needed=needed))]
        issues = []
        group = current.tags.get(_AUTO_SCALING)
        if group and action == "stop":
            issues.append(Issue("warning", t("mutation.instance.auto_scaling", group=group)))
        if action == "stop" and _has_changing_address(current):
            issues.append(Issue("warning", t("mutation.instance.address")))
        return issues

    def plan(self, action: str, current: Resource, old: TagsSpec, new: TagsSpec) -> Plan:
        if action == UPDATE:
            return super().plan(action, current, old, new)
        api, _needed, _shown = _CALLS[action]
        text = t(f"mutation.instance.{action}", name=current.label)
        return Plan((Operation("ec2", api, {"InstanceIds": [current.key.id]}, text),))

    def acted(self, action: str, res: Resource) -> bool:
        return _state(res) in _CALLS[action][2]


def _has_changing_address(res: Resource) -> bool:
    """A public address that is not an Elastic IP is lost when the instance stops."""
    owners = [
        (interface.get("Association") or {}).get("IpOwnerId")
        for interface in res.raw.get("NetworkInterfaces") or []
    ]
    return "amazon" in owners
