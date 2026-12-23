"""Network adapters against moto (CAT-01)."""

from typing import Any

from aws_ops_pane.core.graph import LoadState
from aws_ops_pane.core.model import ResourceKey
from aws_ops_pane.core.registry import registry
from aws_ops_pane.core.view import format_cell
from tests.conftest import TEST_REGION
from tests.resources.helpers import cell, load, name_tag


def test_network_types_are_registered_in_sidebar_order() -> None:  # RES-02
    assert [a.type_id for a in registry.all()][:3] == ["ec2.vpc", "ec2.subnet", "ec2.route-table"]


def test_vpc_subnet_route_table(ec2: Any) -> None:  # CAT-01
    vpc_id = ec2.create_vpc(CidrBlock="10.0.0.0/16", TagSpecifications=name_tag("main", "vpc"))[
        "Vpc"
    ]["VpcId"]
    ec2.associate_vpc_cidr_block(VpcId=vpc_id, CidrBlock="10.1.0.0/16")
    public = ec2.create_subnet(
        VpcId=vpc_id,
        CidrBlock="10.0.1.0/24",
        AvailabilityZone=f"{TEST_REGION}a",
        TagSpecifications=name_tag("public-a", "subnet"),
    )["Subnet"]["SubnetId"]
    private = ec2.create_subnet(
        VpcId=vpc_id, CidrBlock="10.0.2.0/24", AvailabilityZone=f"{TEST_REGION}c"
    )["Subnet"]["SubnetId"]
    custom = ec2.create_route_table(
        VpcId=vpc_id, TagSpecifications=name_tag("public-rt", "route-table")
    )["RouteTable"]["RouteTableId"]
    igw = ec2.create_internet_gateway()["InternetGateway"]["InternetGatewayId"]
    ec2.attach_internet_gateway(InternetGatewayId=igw, VpcId=vpc_id)
    ec2.create_route(RouteTableId=custom, DestinationCidrBlock="0.0.0.0/0", GatewayId=igw)
    ec2.associate_route_table(RouteTableId=custom, SubnetId=public)

    graph = load()
    for type_id in ("ec2.vpc", "ec2.subnet", "ec2.route-table"):
        assert graph.status(type_id).state is LoadState.OK

    vpc = ResourceKey("ec2.vpc", vpc_id)
    res = graph.get(vpc)
    assert res is not None
    assert res.name == "main" and res.tags == {"Name": "main"}
    assert cell(graph, vpc, "cidr") == "10.0.0.0/16"
    assert cell(graph, vpc, "default") is False
    assert cell(graph, vpc, "extra_cidrs") == ["10.1.0.0/16"]
    assert format_cell(cell(graph, vpc, "tags")) == "Name=main"

    main_table = next(
        table.key
        for table in graph.resources("ec2.route-table")
        if table.raw["VpcId"] == vpc_id and table.key.id != custom
    )
    custom_table = ResourceKey("ec2.route-table", custom)

    # subnet -> vpc, and the effective route table (explicit association vs. main)
    public_key = ResourceKey("ec2.subnet", public)
    private_key = ResourceKey("ec2.subnet", private)
    assert cell(graph, public_key, "vpc") == "main"
    assert cell(graph, public_key, "route_table") == "public-rt"
    assert cell(graph, public_key, "az") == f"{TEST_REGION}a"
    assert graph.refs(public_key)["route_table"][0].key == custom_table
    assert graph.refs(private_key)["route_table"][0].key == main_table
    unnamed = graph.get(private_key)
    assert unnamed is not None and unnamed.name is None and unnamed.label == private

    # reverse directions
    assert {ref.key for ref in graph.refs(vpc)["subnets"]} == {public_key, private_key}
    assert {ref.key for ref in graph.refs(vpc)["route_tables"]} == {main_table, custom_table}
    assert [ref.key for ref in graph.refs(custom_table)["subnets"]] == [public_key]

    assert cell(graph, custom_table, "main") is False
    assert cell(graph, main_table, "main") is True
    assert cell(graph, custom_table, "subnet_count") == 1
    assert cell(graph, main_table, "subnet_count") == 1
    assert cell(graph, custom_table, "route_count") == 3  # two local routes + the IGW route
    routes = cell(graph, custom_table, "routes")
    assert isinstance(routes, list)
    assert f"0.0.0.0/0 -> {igw} (active)" in routes
    assert "10.0.0.0/16 -> local (active)" in routes


def test_route_targets_link_to_network_interfaces(ec2: Any) -> None:  # CAT-01
    vpc_id = ec2.create_vpc(CidrBlock="10.0.0.0/16")["Vpc"]["VpcId"]
    subnet = ec2.create_subnet(VpcId=vpc_id, CidrBlock="10.0.1.0/24")["Subnet"]["SubnetId"]
    eni = ec2.create_network_interface(SubnetId=subnet)["NetworkInterface"]["NetworkInterfaceId"]
    table = ec2.create_route_table(VpcId=vpc_id)["RouteTable"]["RouteTableId"]
    ec2.create_route(
        RouteTableId=table, DestinationCidrBlock="192.168.0.0/16", NetworkInterfaceId=eni
    )

    graph = load()
    (ref,) = graph.refs(ResourceKey("ec2.route-table", table))["route_enis"]
    assert ref.key == ResourceKey("ec2.network-interface", eni)
    assert ref.resolved is True
    assert graph.refs(ref.key)["route_tables"][0].key.id == table


def test_only_default_resources_when_nothing_was_created(ec2: Any) -> None:  # CAT-01
    for vpc in ec2.describe_vpcs()["Vpcs"]:  # moto starts with a default VPC; remove it
        for subnet in ec2.describe_subnets(Filters=[{"Name": "vpc-id", "Values": [vpc["VpcId"]]}])[
            "Subnets"
        ]:
            ec2.delete_subnet(SubnetId=subnet["SubnetId"])
        ec2.delete_vpc(VpcId=vpc["VpcId"])
    graph = load()
    assert graph.resources("ec2.vpc") == ()
    assert graph.resources("ec2.subnet") == ()
    assert graph.status("ec2.vpc").state is LoadState.OK
    assert graph.status("ec2.vpc").count == 0


def test_denied_type_does_not_block_the_others(ec2: Any, deny: Any) -> None:  # RES-07
    ec2.create_vpc(CidrBlock="10.0.0.0/16")
    deny("DescribeRouteTables")
    graph = load()
    assert graph.status("ec2.vpc").state is LoadState.OK
    assert graph.status("ec2.subnet").state is LoadState.OK
    assert graph.status("ec2.instance").state is LoadState.OK
    denied = graph.status("ec2.route-table")
    assert denied.state is LoadState.DENIED
    assert denied.message == "Access denied: ec2:DescribeRouteTables"
    assert len(graph.resources("ec2.vpc")) >= 1
    # the effective route table cannot be resolved without route tables, and that is fine
    subnet = graph.resources("ec2.subnet")[0]
    assert "route_table" not in graph.refs(subnet.key)
