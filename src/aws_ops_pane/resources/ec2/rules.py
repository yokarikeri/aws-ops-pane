"""Security group rules: reading, writing them down, editing them (CAT-05, §4.1)."""

import re
from collections.abc import Iterator, Mapping, Sequence
from ipaddress import ip_network
from typing import Annotated, Any, Self

from pydantic import AfterValidator, model_validator

from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.mutator import (
    CREATE,
    CREATED,
    DELETE,
    UPDATE,
    Issue,
    Operation,
    Plan,
    Spec,
    SpecField,
)
from aws_ops_pane.core.timefmt import now_utc
from aws_ops_pane.resources.ec2.tagging import Ec2TagApi
from aws_ops_pane.resources.tags import TagsSpec, tag_list, user_tags

TYPE_ID = "ec2.security-group"
INGRESS = "IpPermissions"
EGRESS = "IpPermissionsEgress"
PEERS = (
    ("IpRanges", "CidrIp"),
    ("Ipv6Ranges", "CidrIpv6"),
    ("PrefixListIds", "PrefixListId"),
    ("UserIdGroupPairs", "GroupId"),
)
ALL = "all"
_PROTOCOLS = {"-1": ALL, "1": "icmp", "6": "tcp", "17": "udp", "58": "icmpv6"}
_ICMP = ("icmp", "icmpv6")
_WITH_PORTS = ("tcp", "udp")
_MAX_PORT = 65535
_MAX_TEXT = 255
_VPC = "ec2.vpc"
_EVERYTHING = {"IpProtocol": "-1", "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}
"""The outbound rule that AWS gives to every new group."""

_PORTS = re.compile(r"^(\d{1,5})(?:\s*-\s*(\d{1,5}))?$")
_ICMP_TYPE = re.compile(r"^type (\d{1,3})(?: code (\d{1,3}))?$")
_GROUP = re.compile(r"^(?:\d{12}/)?sg-[0-9a-f]+$")
_PREFIX_LIST = re.compile(r"^pl-[0-9a-f]+$")
_DESCRIPTION = re.compile(r"^[a-zA-Z0-9. _\-:/()#,@\[\]+=&;{}!$*]{0,255}$")


# --------------------------------------------------------------------------- reading


def protocol_text(permission: Mapping[str, Any]) -> str:
    raw = str(permission.get("IpProtocol", "?"))
    return _PROTOCOLS.get(raw, raw)


def ports_text(permission: Mapping[str, Any]) -> str:
    """``443``, ``8000-8080`` or ``all``; for ICMP the type and code."""
    first, last = permission.get("FromPort"), permission.get("ToPort")
    protocol = protocol_text(permission)
    if first is None or first == -1 or protocol == ALL:
        return ALL
    if protocol in _ICMP:
        return f"type {first}" if last in (None, -1) else f"type {first} code {last}"
    if (first, last) == (0, _MAX_PORT):
        return ALL
    return str(first) if last in (None, first) else f"{first}-{last}"


def peers(res: Resource, side: str) -> Iterator[tuple[dict[str, Any], str, dict[str, Any], str]]:
    """(permission, name of the peer list, peer entry, peer id) for every rule."""
    for permission in res.raw.get(side) or []:
        for list_field, id_field in PEERS:
            for peer in permission.get(list_field) or []:
                yield permission, list_field, peer, str(peer.get(id_field, "?"))


def peer_text(res: Resource, peer: Mapping[str, Any], peer_id: str) -> str:
    """The id, with the account in front if a group belongs to another one."""
    account = peer.get("UserId") if "GroupId" in peer else None
    return f"{account}/{peer_id}" if account and account != res.raw.get("OwnerId") else peer_id


# --------------------------------------------------------------------------- the spec


def _protocol(value: str) -> str:
    text = _PROTOCOLS.get(value.strip().lower(), value.strip().lower())
    if text in _PROTOCOLS.values() or (text.isdigit() and int(text) <= 255):
        return text
    raise ValueError(t("mutation.sg.protocol"))


def _peer(value: str) -> str:
    text = value.strip()
    if _GROUP.match(text) or _PREFIX_LIST.match(text):
        return text
    try:
        network = ip_network(text, strict=False)
    except ValueError:
        raise ValueError(t("mutation.sg.peer")) from None
    if "/" not in text:
        raise ValueError(t("mutation.sg.prefix", cidr=network))
    if ip_network(text.rpartition("/")[0]).network_address != network.network_address:
        raise ValueError(t("mutation.sg.host_bits", cidr=network))
    return str(network)


def _description(value: str | None) -> str | None:
    if value and not _DESCRIPTION.match(value):
        raise ValueError(t("mutation.sg.description"))
    return value or None


def _ports(protocol: str, value: str) -> str:
    """The normal form of ``ports``. Raises ValueError."""
    text = " ".join(value.lower().split())
    if text == ALL:
        return ALL
    if protocol in _WITH_PORTS:
        match = _PORTS.match(text)
        if match is None:
            raise ValueError(t("mutation.sg.ports"))
        first, last = int(match[1]), int(match[2] or match[1])
        if last > _MAX_PORT or first > last:
            raise ValueError(t("mutation.sg.port_range"))
        if (first, last) == (0, _MAX_PORT):
            return ALL
        return str(first) if first == last else f"{first}-{last}"
    if protocol in _ICMP:
        match = _ICMP_TYPE.match(text)
        if match is None or any(int(part) > 255 for part in match.groups() if part):
            raise ValueError(t("mutation.sg.icmp"))
        return text
    raise ValueError(t("mutation.sg.ports_all", protocol=protocol))


type _Key = tuple[str, str, str]


class _Rule(Spec):
    protocol: Annotated[str, AfterValidator(_protocol)]
    ports: str

    @model_validator(mode="after")
    def _normalize(self) -> Self:
        object.__setattr__(self, "ports", _ports(self.protocol, self.ports))  # frozen
        return self

    @property
    def peer(self) -> str:
        raise NotImplementedError

    @property
    def text(self) -> str:
        return f"{self.protocol}/{self.ports} {self.peer}"


class IngressRule(_Rule):
    source: Annotated[str, AfterValidator(_peer)]
    description: Annotated[str | None, AfterValidator(_description)] = None

    @property
    def peer(self) -> str:
        return self.source


class EgressRule(_Rule):
    destination: Annotated[str, AfterValidator(_peer)]
    description: Annotated[str | None, AfterValidator(_description)] = None

    @property
    def peer(self) -> str:
        return self.destination


def _sort_key(rule: IngressRule | EgressRule) -> tuple[str, int, str, str]:
    number = re.search(r"\d+", rule.ports)
    return rule.protocol, int(number[0]) if number else -1, rule.ports, rule.peer


def _key(rule: IngressRule | EgressRule) -> _Key:
    return rule.protocol, rule.ports, rule.peer


def _unique[R: (IngressRule, EgressRule)](rules: tuple[R, ...]) -> tuple[R, ...]:
    seen: set[_Key] = set()
    for rule in rules:
        if _key(rule) in seen:
            raise ValueError(t("mutation.sg.duplicate", rule=rule.text))
        seen.add(_key(rule))
    return tuple(sorted(rules, key=_sort_key))


class SecurityGroupSpec(TagsSpec):
    group_name: Annotated[str, SpecField("col.group_name", read_only=True)]
    description: Annotated[str, SpecField("col.description", read_only=True)]
    vpc_id: Annotated[str, SpecField("col.vpc_id", read_only=True)]
    ingress: Annotated[
        tuple[IngressRule, ...],
        SpecField("spec.ec2.security-group.ingress", item_key=("protocol", "ports", "source")),
        AfterValidator(_unique),
    ]
    egress: Annotated[
        tuple[EgressRule, ...],
        SpecField("spec.ec2.security-group.egress", item_key=("protocol", "ports", "destination")),
        AfterValidator(_unique),
    ]


def _identity_issues(new: SecurityGroupSpec, graph: ResourceGraph) -> Iterator[Issue]:
    """What only matters for a new group: it cannot be changed afterwards."""

    def issue(field: str, key: str, **values: object) -> Issue:
        return Issue("error", t(key, **values), (field,))

    for field in ("group_name", "description"):
        value = getattr(new, field)
        if not value.strip():
            yield issue(field, "mutation.error.missing")
        elif not _DESCRIPTION.match(value) or len(value) > _MAX_TEXT:
            yield issue(field, "mutation.sg.description")
    if new.group_name.startswith("sg-") or new.group_name == "default":
        yield issue("group_name", "mutation.sg.name")
    if not new.vpc_id:
        yield issue("vpc_id", "mutation.error.missing")
    elif graph.is_loaded(_VPC) and graph.get(ResourceKey(_VPC, new.vpc_id)) is None:
        yield issue("vpc_id", "mutation.unknown_vpc", vpc=new.vpc_id)
    for group in graph.resources(TYPE_ID):
        if (group.raw.get("GroupName"), group.raw.get("VpcId")) == (new.group_name, new.vpc_id):
            yield issue("group_name", "mutation.sg.taken", id=group.key.id)


# --------------------------------------------------------------------------- writing


def _range(rule: IngressRule | EgressRule) -> dict[str, Any]:
    """``IpProtocol`` and the ports as the API wants them."""
    numbers = [int(number) for number in re.findall(r"\d+", rule.ports)]
    if rule.protocol in _WITH_PORTS:
        first, last = (numbers[0], numbers[-1]) if numbers else (0, _MAX_PORT)
    elif rule.protocol in _ICMP:
        first, last = [*numbers, -1, -1][:2]
    else:
        return {"IpProtocol": "-1" if rule.protocol == ALL else rule.protocol}
    return {"IpProtocol": rule.protocol, "FromPort": first, "ToPort": last}


def _peer_entry(peer: str) -> tuple[str, dict[str, str]]:
    if "sg-" in peer:
        account, _, group = peer.rpartition("/")
        return "UserIdGroupPairs", {"GroupId": group, **({"UserId": account} if account else {})}
    if peer.startswith("pl-"):
        return "PrefixListIds", {"PrefixListId": peer}
    if ":" in peer:
        return "Ipv6Ranges", {"CidrIpv6": peer}
    return "IpRanges", {"CidrIp": peer}


def _permission(rule: IngressRule | EgressRule) -> dict[str, Any]:
    list_field, entry = _peer_entry(rule.peer)
    if rule.description:
        entry["Description"] = rule.description
    return {**_range(rule), list_field: [entry]}


def _existing(res: Resource, side: str) -> dict[_Key, list[dict[str, Any]]]:
    """The present rules as AWS spells them, each as a permission with one peer."""
    found: dict[_Key, list[dict[str, Any]]] = {}
    for permission, list_field, peer, peer_id in peers(res, side):
        entry = {name: value for name, value in peer.items() if name != "Description"}
        if list_field == "UserIdGroupPairs":
            entry = {name: entry[name] for name in ("GroupId", "UserId") if name in entry}
        spelled: dict[str, Any] = {
            name: permission[name]
            for name in ("IpProtocol", "FromPort", "ToPort")
            if name in permission
        }
        key = (protocol_text(permission), ports_text(permission), peer_text(res, peer, peer_id))
        found.setdefault(key, []).append({**spelled, list_field: [entry]})
    return found


class SecurityGroupMutator(Ec2TagApi[SecurityGroupSpec]):
    """Rules and tags. Rules are added before others are removed, so nobody is cut off."""

    spec_model = SecurityGroupSpec
    actions = frozenset({CREATE, UPDATE, DELETE})

    def to_spec(self, res: Resource, graph: ResourceGraph) -> SecurityGroupSpec:
        def rules(side: str, peer_field: str) -> list[dict[str, Any]]:
            found: dict[_Key, dict[str, Any]] = {}
            for permission, _list, peer, peer_id in peers(res, side):
                text = peer_text(res, peer, peer_id)
                key = (protocol_text(permission), ports_text(permission), text)
                found.setdefault(
                    key,
                    {
                        "protocol": key[0],
                        "ports": key[1],
                        peer_field: text,
                        "description": peer.get("Description"),
                    },
                )
            return list(found.values())

        return SecurityGroupSpec.model_validate(
            {
                "group_name": res.raw.get("GroupName", ""),
                "description": res.raw.get("Description", ""),
                "vpc_id": res.raw.get("VpcId", ""),
                "ingress": rules(INGRESS, "source"),
                "egress": rules(EGRESS, "destination"),
                "tags": user_tags(res),
            }
        )

    def resolve(
        self, current: Resource | None, new: SecurityGroupSpec, graph: ResourceGraph
    ) -> SecurityGroupSpec:
        """``<own account>/sg-…`` is the same as ``sg-…``."""
        if current is None:
            return new
        own = f"{current.raw.get('OwnerId')}/"

        def shortened[R: (IngressRule, EgressRule)](rules: tuple[R, ...], field: str) -> Any:
            return _unique(
                tuple(
                    rule.model_copy(update={field: rule.peer.removeprefix(own)}) for rule in rules
                )
            )

        ingress = shortened(new.ingress, "source")
        egress = shortened(new.egress, "destination")
        return new.model_copy(update={"ingress": ingress, "egress": egress})

    def validate(
        self, old: SecurityGroupSpec, new: SecurityGroupSpec, graph: ResourceGraph
    ) -> Sequence[Issue]:
        issues = [] if old.group_name else list(_identity_issues(new, graph))
        if not graph.is_loaded(TYPE_ID):
            return issues
        known = {rule.peer for rule in (*old.ingress, *old.egress)}
        wanted = dict.fromkeys(rule.peer for rule in (*new.ingress, *new.egress))
        return issues + [
            Issue("warning", t("mutation.sg.unknown_group", group=peer))
            for peer in wanted
            if peer.startswith("sg-")
            and peer not in known
            and graph.get(ResourceKey(TYPE_ID, peer)) is None
        ]

    # ------------------------------------------------------------------ create and delete

    def blank(self, near: Resource | None, graph: ResourceGraph) -> SecurityGroupSpec:
        """In the network of the selected group, or in the only one there is."""
        vpcs = graph.resources(_VPC)
        vpc = near.raw.get("VpcId") if near is not None else None
        if not vpc and len(vpcs) == 1:
            vpc = vpcs[0].key.id
        everything = EgressRule(protocol=ALL, ports=ALL, destination="0.0.0.0/0")
        return SecurityGroupSpec(
            group_name="",
            description="",
            vpc_id=vpc or "",
            ingress=(),
            egress=(everything,),
            tags={},
        )

    def new_name(self, new: SecurityGroupSpec) -> str:
        return new.group_name

    def plan_create(self, new: SecurityGroupSpec) -> Plan:
        params: dict[str, Any] = {
            "GroupName": new.group_name,
            "Description": new.description,
            "VpcId": new.vpc_id,
        }
        if new.tags:
            tags = {"ResourceType": "security-group", "Tags": tag_list(new.tags)}
            params["TagSpecifications"] = [tags]
        text = t("mutation.sg.create", name=new.group_name, vpc=new.vpc_id)
        create = Operation("ec2", "CreateSecurityGroup", params, text, creates="GroupId")
        fresh = Resource(
            ResourceKey(TYPE_ID, CREATED),
            {"VpcId": new.vpc_id, EGRESS: [_EVERYTHING]},
            name=None,
            arn=None,
            tags=new.tags,
            fetched_at=now_utc(),
        )
        rules = self.plan(UPDATE, fresh, self.to_spec(fresh, ResourceGraph()), new)
        return Plan((create, *rules.operations))

    def check(self, action: str, current: Resource, graph: ResourceGraph) -> Sequence[Issue]:
        if current.raw.get("GroupName") == "default":
            return [Issue("error", t("mutation.sg.default"))]
        users = [ref.key for refs in graph.refs(current.key).values() for ref in refs]
        names = sorted({graph.display_name(key) for key in users if key.type_id != _VPC})
        if not names:
            return ()
        shown = ", ".join(names[:5]) + (" …" if len(names) > 5 else "")
        return [Issue("warning", t("mutation.sg.in_use", users=shown))]

    def _delete(self, current: Resource) -> Plan:
        text = t("mutation.sg.delete", name=current.label)
        params = {"GroupId": current.key.id}
        return Plan((Operation("ec2", "DeleteSecurityGroup", params, text, destructive=True),))

    # ------------------------------------------------------------------ update

    def plan(
        self, action: str, current: Resource, old: SecurityGroupSpec, new: SecurityGroupSpec
    ) -> Plan:
        if action == DELETE:
            return self._delete(current)
        add: list[Operation] = []
        describe: list[Operation] = []
        remove: list[Operation] = []
        sides: tuple[tuple[str, str, Sequence[Any], Sequence[Any]], ...] = (
            ("Ingress", INGRESS, old.ingress, new.ingress),
            ("Egress", EGRESS, old.egress, new.egress),
        )
        for name, side, before, after in sides:
            present = {_key(rule): rule for rule in before}
            wanted = {_key(rule): rule for rule in after}
            existing = _existing(current, side)

            def call(
                api: str,
                message: str,
                rules: Sequence[Any],
                permissions: list[dict[str, Any]],
                direction: str = t(f"mutation.sg.{name.lower()}"),
            ) -> Operation:
                params = {"GroupId": current.key.id, "IpPermissions": permissions}
                text = t(message, direction=direction, rules=", ".join(rule.text for rule in rules))
                return Operation("ec2", api, params, text)

            added = [rule for key, rule in wanted.items() if key not in present]
            removed = [rule for key, rule in present.items() if key not in wanted]
            described = [
                rule
                for key, rule in wanted.items()
                if key in present and rule.description != present[key].description
            ]
            if added:
                permissions = [_permission(rule) for rule in added]
                api = f"AuthorizeSecurityGroup{name}"
                add.append(call(api, "mutation.sg.add", added, permissions))
            if described:
                permissions = [
                    _with_description(permission, rule.description)
                    for rule in described
                    for permission in existing[_key(rule)]
                ]
                api = f"UpdateSecurityGroupRuleDescriptions{name}"
                describe.append(call(api, "mutation.sg.describe", described, permissions))
            if removed:
                permissions = [item for rule in removed for item in existing[_key(rule)]]
                api = f"RevokeSecurityGroup{name}"
                remove.append(call(api, "mutation.sg.remove", removed, permissions))
        return Plan((*add, *describe, *remove, *self.tag_operations(current, old, new)))


def _with_description(permission: dict[str, Any], description: str | None) -> dict[str, Any]:
    """Leaving the description out removes it."""
    (list_field,) = (name for name, _id in PEERS if name in permission)
    entry = {**permission[list_field][0], **({"Description": description} if description else {})}
    return {**permission, list_field: [entry]}
