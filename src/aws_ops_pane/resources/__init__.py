"""Resource adapters. Importing this package registers every adapter listed below.

Adapters are listed explicitly (no runtime discovery) so that what the app supports can
be read from this file. The order here is the order in the sidebar.
"""

from importlib import import_module

ADAPTER_MODULES = (
    "aws_ops_pane.resources.ec2.vpc",
    "aws_ops_pane.resources.ec2.subnet",
    "aws_ops_pane.resources.ec2.route_table",
    "aws_ops_pane.resources.ec2.internet_gateway",
    "aws_ops_pane.resources.ec2.nat_gateway",
    "aws_ops_pane.resources.ec2.vpc_endpoint",
    "aws_ops_pane.resources.ec2.transit_gateway",
    "aws_ops_pane.resources.ec2.security_group",
    "aws_ops_pane.resources.ec2.network_interface",
    "aws_ops_pane.resources.ec2.elastic_ip",
    "aws_ops_pane.resources.route53.hosted_zone",
    "aws_ops_pane.resources.elbv2.load_balancer",
    "aws_ops_pane.resources.elbv2.listener",
    "aws_ops_pane.resources.elbv2.listener_rule",
    "aws_ops_pane.resources.elbv2.target_group",
    "aws_ops_pane.resources.acm.certificate",
    "aws_ops_pane.resources.ec2.instance",
    "aws_ops_pane.resources.autoscaling.group",
    "aws_ops_pane.resources.ec2.launch_template",
    "aws_ops_pane.resources.ec2.image",
    "aws_ops_pane.resources.ec2.volume",
    "aws_ops_pane.resources.iam.instance_profile",
    "aws_ops_pane.resources.iam.role",
)

for _module in ADAPTER_MODULES:
    import_module(_module)
