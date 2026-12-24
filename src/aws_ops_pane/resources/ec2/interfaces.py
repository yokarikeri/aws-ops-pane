"""Finding the interface behind an instance id, for specs that accept both."""

from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import ResourceKey

INSTANCE = "ec2.instance"
INTERFACE = "ec2.network-interface"


def interface_of(target: str, graph: ResourceGraph) -> str:
    """The primary interface if ``target`` is an instance, otherwise ``target`` itself."""
    if not target.startswith("i-"):
        return target
    res = graph.get(ResourceKey(INSTANCE, target))
    for interface in (res.raw.get("NetworkInterfaces") or []) if res is not None else []:
        if (interface.get("Attachment") or {}).get("DeviceIndex") == 0:
            return str(interface["NetworkInterfaceId"])
    raise ValueError(t("mutation.no_interface", id=target))


def is_unknown_interface(target: str, graph: ResourceGraph) -> bool:
    """Whether an interface is missing from what has been loaded."""
    return (
        target.startswith("eni-")
        and graph.is_loaded(INTERFACE)
        and graph.get(ResourceKey(INTERFACE, target)) is None
    )
