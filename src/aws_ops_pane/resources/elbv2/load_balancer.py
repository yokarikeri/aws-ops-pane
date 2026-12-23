"""elbv2.load-balancer (docs/specs/08-resource-catalog.md §3.2)."""

from collections.abc import Iterable

from aws_ops_pane.core.adapter import (
    ColumnDef,
    FetchContext,
    RelationDef,
    ResourceAdapter,
    name_column,
    ref_column,
    tags_column,
)
from aws_ops_pane.core.model import Resource
from aws_ops_pane.core.registry import register
from aws_ops_pane.resources.elbv2.common import LOAD_BALANCER, elb_resource, fetch_tags, paginate


@register
class LoadBalancerAdapter(ResourceAdapter):
    type_id = LOAD_BALANCER
    service = "elbv2"
    title = "view.elbv2.load-balancer"
    category = "nav.load_balancing"
    columns = (
        name_column(),
        ColumnDef("type", "col.type", "Type", priority=70, min_width=11, max_width=12),
        ColumnDef("scheme", "col.scheme", "Scheme", priority=65, min_width=15, max_width=15),
        ColumnDef("state", "col.state", "State.Code", kind="state", priority=75, max_width=15),
        ColumnDef("dns_name", "col.dns_name", "DNSName", min_width=20, truncate="middle"),
        ref_column("vpc", "col.vpc", "vpc"),
        ColumnDef("azs", "col.azs", "AvailabilityZones[].ZoneName", default=False),
        ref_column("security_groups", "col.security_groups", "security_groups", default=False),
        ColumnDef("ip_address_type", "col.ip_address_type", "IpAddressType", default=False),
        ColumnDef("created_at", "col.created_at", "CreatedTime", kind="datetime", default=False),
        ColumnDef("arn", "col.arn", "LoadBalancerArn", default=False, max_width=80),
        tags_column(),
    )
    relations = (
        RelationDef("vpc", "ec2.vpc", "VpcId", reverse="load_balancers"),
        RelationDef(
            "subnets", "ec2.subnet", "AvailabilityZones[].SubnetId", reverse="load_balancers"
        ),
        RelationDef(
            "security_groups", "ec2.security-group", "SecurityGroups[]", reverse="load_balancers"
        ),
    )

    def fetch(self, ctx: FetchContext) -> Iterable[Resource]:
        found = list(paginate(ctx, "describe_load_balancers", "LoadBalancers"))
        tags = fetch_tags(ctx, [raw["LoadBalancerArn"] for raw in found])
        for raw in found:
            arn = raw["LoadBalancerArn"]
            yield elb_resource(self.type_id, arn, raw["LoadBalancerName"], raw, tags.get(arn))
