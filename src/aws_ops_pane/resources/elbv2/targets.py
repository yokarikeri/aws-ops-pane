"""Registering and deregistering targets (CAT-05, §4.1)."""

from collections.abc import Sequence
from ipaddress import ip_address
from typing import Annotated, Any

from pydantic import AfterValidator, Field

from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.mutator import Issue, Operation, Plan, Spec, SpecField
from aws_ops_pane.resources.elbv2.tagging import ElbTagApi
from aws_ops_pane.resources.tags import TagsSpec, user_tags

_INSTANCE = "ec2.instance"
_DRAINING = "draining"


def state_of(target: dict[str, Any]) -> str:
    return str((target.get("TargetHealth") or {}).get("State", "?"))


def registered_targets(res: Resource) -> list[dict[str, Any]]:
    """Targets being deregistered are still listed for a while; they do not count."""
    listed = res.raw.get("TargetHealthDescriptions") or []
    return [target for target in listed if state_of(target) != _DRAINING]


def _blank(value: str | None) -> str | None:
    return value or None


class Target(Spec):
    id: Annotated[str, Field(min_length=1)]
    port: Annotated[int | None, Field(ge=1, le=65535)] = None
    availability_zone: Annotated[str | None, AfterValidator(_blank)] = None

    @property
    def text(self) -> str:
        return self.id if self.port is None else f"{self.id}:{self.port}"

    @property
    def key(self) -> tuple[str, int | None]:
        return self.id, self.port


def _unique(targets: tuple[Target, ...]) -> tuple[Target, ...]:
    seen = set()
    for target in targets:
        if target.key in seen:
            raise ValueError(t("mutation.targets.duplicate", target=target.text))
        seen.add(target.key)
    return tuple(sorted(targets, key=lambda target: (target.id, target.port or 0)))


class TargetGroupSpec(TagsSpec):
    target_type: Annotated[str, SpecField("col.target_type", read_only=True)]
    targets: Annotated[
        tuple[Target, ...],
        SpecField("spec.elbv2.target-group.targets", item_key=("id", "port")),
        AfterValidator(_unique),
    ]


def _fits(target_type: str, target_id: str) -> bool:
    match target_type:
        case "instance":
            return target_id.startswith("i-")
        case "ip":
            try:
                ip_address(target_id)
            except ValueError:
                return False
            return True
        case _:
            return target_id.startswith("arn:")


class TargetGroupMutator(ElbTagApi[TargetGroupSpec]):
    """Targets and tags. New targets are registered before others are taken out."""

    spec_model = TargetGroupSpec

    def to_spec(self, res: Resource, graph: ResourceGraph) -> TargetGroupSpec:
        targets = [
            {
                "id": item["Target"]["Id"],
                "port": item["Target"].get("Port"),
                "availability_zone": item["Target"].get("AvailabilityZone"),
            }
            for item in registered_targets(res)
        ]
        return TargetGroupSpec.model_validate(
            {
                "target_type": res.raw.get("TargetType", ""),
                "targets": targets,
                "tags": user_tags(res),
            }
        )

    def resolve(
        self, current: Resource | None, new: TargetGroupSpec, graph: ResourceGraph
    ) -> TargetGroupSpec:
        """Fill in what may be left out: the port of the group, a zone that is known."""
        assert current is not None  # target groups are not created here
        port = current.raw.get("Port")
        zones = {
            (item["Target"]["Id"], item["Target"].get("Port")): item["Target"].get(
                "AvailabilityZone"
            )
            for item in registered_targets(current)
        }
        targets = []
        for target in new.targets:
            full = target.model_copy(update={"port": target.port or port})
            zone = full.availability_zone or zones.get(full.key)
            targets.append(full.model_copy(update={"availability_zone": zone}))
        return new.model_copy(update={"targets": _unique(tuple(targets))})

    def validate(
        self, old: TargetGroupSpec, new: TargetGroupSpec, graph: ResourceGraph
    ) -> Sequence[Issue]:
        present = {target.key: target for target in old.targets}
        issues = []
        for target in new.targets:
            before = present.get(target.key)
            if before is not None:
                if before.availability_zone != target.availability_zone:
                    message = t("mutation.targets.zone", target=target.text)
                    issues.append(Issue("error", message, ("targets",)))
            elif not _fits(new.target_type, target.id):
                message = t("mutation.targets.type", target=target.id, type=new.target_type)
                issues.append(Issue("error", message, ("targets",)))
            elif (
                new.target_type == "instance"
                and graph.is_loaded(_INSTANCE)
                and graph.get(ResourceKey(_INSTANCE, target.id)) is None
            ):
                message = t("mutation.targets.unknown_instance", target=target.id)
                issues.append(Issue("warning", message))
        return issues

    def reached(self, desired: TargetGroupSpec, actual: TargetGroupSpec) -> bool:
        """The zone does not count: AWS finds out the one of an address in the VPC."""
        wanted, found = ({target.key for target in spec.targets} for spec in (desired, actual))
        return wanted == found and desired.tags == actual.tags

    def plan(
        self, action: str, current: Resource, old: TargetGroupSpec, new: TargetGroupSpec
    ) -> Plan:
        present, wanted = ({target.key: target for target in spec.targets} for spec in (old, new))
        operations = []
        for api, message, targets in (
            (
                "RegisterTargets",
                "mutation.targets.register",
                [target for key, target in wanted.items() if key not in present],
            ),
            (
                "DeregisterTargets",
                "mutation.targets.deregister",
                [target for key, target in present.items() if key not in wanted],
            ),
        ):
            if targets:
                params = {
                    "TargetGroupArn": current.key.id,
                    "Targets": [_parameter(target) for target in targets],
                }
                text = t(message, targets=", ".join(target.text for target in targets))
                operations.append(Operation("elbv2", api, params, text))
        return Plan((*operations, *self.tag_operations(current, old, new)))


def _parameter(target: Target) -> dict[str, Any]:
    fields = {"Id": target.id, "Port": target.port, "AvailabilityZone": target.availability_zone}
    return {name: value for name, value in fields.items() if value is not None}
