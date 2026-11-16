"""Allow ``python -m aws_ops_pane``."""

import sys

from aws_ops_pane.cli import main

if __name__ == "__main__":
    sys.exit(main())
