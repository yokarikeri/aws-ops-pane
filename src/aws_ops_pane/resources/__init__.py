"""Resource adapters. Importing this package registers every adapter listed below.

Adapters are listed explicitly (no runtime discovery) so that what the app supports can
be read from this file. The order here is the order in the sidebar.
"""

from importlib import import_module

ADAPTER_MODULES = (
    "aws_ops_pane.resources.ec2.vpc",
    "aws_ops_pane.resources.ec2.subnet",
    "aws_ops_pane.resources.ec2.route_table",
    "aws_ops_pane.resources.ec2.security_group",
)

for _module in ADAPTER_MODULES:
    import_module(_module)
