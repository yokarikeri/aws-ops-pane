"""One resource of every type, created through boto3 (in moto or in AWS Emulator)."""

import json
from dataclasses import dataclass
from typing import Any

from aws_ops_pane.aws.clients import ClientFactory

_TRUST = {
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Principal": {"Service": "ec2.amazonaws.com"},
            "Action": "sts:AssumeRole",
        }
    ],
}
_POLICY = {
    "Version": "2012-10-17",
    "Statement": [{"Effect": "Allow", "Action": "s3:GetObject", "Resource": "*"}],
}


@dataclass(frozen=True)
class Stack:
    vpc: str
    subnets: tuple[str, str]
    route_table: str
    group: str
    instance: str
    interface: str
    address: str
    volume: str
    balancer: str
    listener: str
    rule: str
    target_group: str
    role: str
    policy: str


def _tags(kind: str, name: str) -> list[dict[str, Any]]:
    return [{"ResourceType": kind, "Tags": [{"Key": "Name", "Value": name}]}]


def build_stack(clients: ClientFactory, region: str) -> Stack:
    ec2, elbv2, iam = (clients.client(name) for name in ("ec2", "elbv2", "iam"))

    vpc = ec2.create_vpc(CidrBlock="10.0.0.0/16", TagSpecifications=_tags("vpc", "main"))["Vpc"][
        "VpcId"
    ]
    subnet_a, subnet_b = (
        ec2.create_subnet(
            VpcId=vpc,
            CidrBlock=f"10.0.{index}.0/24",
            AvailabilityZone=f"{region}{zone}",
            TagSpecifications=_tags("subnet", f"app-{zone}"),
        )["Subnet"]["SubnetId"]
        for index, zone in enumerate("ac")
    )
    route_table = ec2.create_route_table(VpcId=vpc)["RouteTable"]["RouteTableId"]
    ec2.associate_route_table(RouteTableId=route_table, SubnetId=subnet_a)
    group = ec2.create_security_group(GroupName="web", Description="web", VpcId=vpc)["GroupId"]
    https = {"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443}
    ec2.authorize_security_group_ingress(
        GroupId=group, IpPermissions=[{**https, "IpRanges": [{"CidrIp": "203.0.113.0/24"}]}]
    )

    role = "app-role"
    iam.create_role(
        RoleName=role,
        AssumeRolePolicyDocument=json.dumps(_TRUST),
        Description="for tests",
        Tags=[{"Key": "team", "Value": "web"}],
    )
    document = json.dumps(_POLICY)
    policy = iam.create_policy(PolicyName="read", PolicyDocument=document)["Policy"]["Arn"]
    iam.attach_role_policy(RoleName=role, PolicyArn=policy)
    iam.put_role_policy(RoleName=role, PolicyName="inline", PolicyDocument=document)
    iam.create_instance_profile(InstanceProfileName=role)
    iam.add_role_to_instance_profile(InstanceProfileName=role, RoleName=role)

    images = ec2.describe_images(
        Owners=["amazon"], Filters=[{"Name": "name", "Values": ["al2023-ami-*-x86_64"]}]
    )["Images"]
    instance = ec2.run_instances(
        ImageId=images[0]["ImageId"],
        InstanceType="t3.micro",
        MinCount=1,
        MaxCount=1,
        SubnetId=subnet_a,
        SecurityGroupIds=[group],
        IamInstanceProfile={"Name": role},
        TagSpecifications=_tags("instance", "web-1"),
    )["Instances"][0]["InstanceId"]
    ec2.get_waiter("instance_running").wait(
        InstanceIds=[instance], WaiterConfig={"Delay": 1, "MaxAttempts": 30}
    )

    interface = ec2.create_network_interface(
        SubnetId=subnet_b, Groups=[group], TagSpecifications=_tags("network-interface", "spare")
    )["NetworkInterface"]["NetworkInterfaceId"]
    address = ec2.allocate_address(Domain="vpc", TagSpecifications=_tags("elastic-ip", "spare"))
    volume = ec2.create_volume(
        AvailabilityZone=f"{region}a",
        Size=2,
        VolumeType="gp3",
        TagSpecifications=_tags("volume", "data"),
    )["VolumeId"]

    balancer = elbv2.create_load_balancer(
        Name="web",
        Subnets=[subnet_a, subnet_b],
        SecurityGroups=[group],
        Scheme="internal",
        Tags=[{"Key": "team", "Value": "web"}],
    )["LoadBalancers"][0]["LoadBalancerArn"]
    target_group = elbv2.create_target_group(
        Name="web-tg", Protocol="HTTP", Port=80, VpcId=vpc, TargetType="instance"
    )["TargetGroups"][0]["TargetGroupArn"]
    elbv2.register_targets(TargetGroupArn=target_group, Targets=[{"Id": instance}])
    listener = elbv2.create_listener(
        LoadBalancerArn=balancer,
        Protocol="HTTP",
        Port=80,
        DefaultActions=[{"Type": "forward", "TargetGroupArn": target_group}],
    )["Listeners"][0]["ListenerArn"]
    rule = elbv2.create_rule(
        ListenerArn=listener,
        Priority=10,
        Conditions=[{"Field": "path-pattern", "Values": ["/api/*"]}],
        Actions=[{"Type": "forward", "TargetGroupArn": target_group}],
    )["Rules"][0]["RuleArn"]

    return Stack(
        vpc=vpc,
        subnets=(subnet_a, subnet_b),
        route_table=route_table,
        group=group,
        instance=instance,
        interface=interface,
        address=address["AllocationId"],
        volume=volume,
        balancer=balancer,
        listener=listener,
        rule=rule,
        target_group=target_group,
        role=role,
        policy=policy,
    )
