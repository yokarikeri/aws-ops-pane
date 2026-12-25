"""ec2.vpc-endpoint (docs/specs/08-resource-catalog.md §3.1)."""

import json
from collections.abc import Sequence

from aws_ops_pane.core.adapter import (
    ColumnDef,
    RelationDef,
    id_column,
    name_column,
    ref_column,
    tags_column,
)
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.ec2.common import Ec2AdapterById


def _policy(res: Resource, _graph: ResourceGraph) -> str | None:
    """The API returns the policy as JSON text on one line."""
    text = res.raw.get("PolicyDocument")
    return json.dumps(json.loads(text), indent=2, ensure_ascii=False) if text else None


_POLICY = ColumnDef("policy", "col.endpoint_policy", _policy)


@register
class VpcEndpointAdapter(Ec2AdapterById):
    type_id = "ec2.vpc-endpoint"
    operation = "describe_vpc_endpoints"
    result_key = "VpcEndpoints"
    id_field = "VpcEndpointId"
    id_param = "VpcEndpointIds"
    set_like_paths = (
        "DnsEntries",
        "Groups",
        "Ipv4Prefixes",
        "Ipv6Prefixes",
        "NetworkInterfaceIds",
        "RouteTableIds",
        "SubnetIds",
    )
    title = "view.ec2.vpc-endpoint"
    category = "nav.network"
    columns = (
        name_column(),
        id_column("col.vpc_endpoint_id"),
        ColumnDef(
            "service",
            "col.service",
            "ServiceName",
            priority=80,
            min_width=16,
            max_width=48,
            truncate="start",  # the service is named last
        ),
        ColumnDef("type", "col.kind", "VpcEndpointType", min_width=9, max_width=19),
        ColumnDef("state", "col.state", "State", kind="state", priority=70, max_width=17),
        ref_column("vpc", "col.vpc", "vpc"),
        ref_column("subnets", "col.subnet", "subnets", default=False),
        ref_column("security_groups", "col.security_groups", "security_groups", default=False),
        ColumnDef(
            "private_dns", "col.private_dns", "PrivateDnsEnabled", kind="bool", default=False
        ),
        ColumnDef("dns_name", "col.dns_name", "DnsEntries[].DnsName", default=False, max_width=80),
        ColumnDef(
            "created_at", "col.created_at", "CreationTimestamp", kind="datetime", default=False
        ),
        ColumnDef("owner", "col.owner", "OwnerId", default=False, max_width=12),
        tags_column(),
    )
    relations = (
        RelationDef("vpc", "ec2.vpc", "VpcId", reverse="vpc_endpoints"),
        RelationDef("subnets", "ec2.subnet", "SubnetIds", reverse="vpc_endpoints"),
        RelationDef(
            "security_groups", "ec2.security-group", "Groups[].GroupId", reverse="vpc_endpoints"
        ),
        RelationDef(
            "network_interfaces",
            "ec2.network-interface",
            "NetworkInterfaceIds",
            reverse="vpc_endpoints",
        ),
        RelationDef("route_tables", "ec2.route-table", "RouteTableIds", reverse="vpc_endpoints"),
    )

    def detail_fields(self, res: Resource) -> Sequence[ColumnDef]:
        return (*self.columns, _POLICY)
