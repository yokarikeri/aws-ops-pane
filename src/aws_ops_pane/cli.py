"""Command line entry point (docs/specs/07-config.md §3.4)."""

import argparse
import sys
from collections.abc import Sequence

from aws_ops_pane import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aws-ops-pane",
        description="TUI mini AWS management console for day-to-day operations.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--profile", help="AWS profile name")
    parser.add_argument("--region", help="AWS region")
    parser.add_argument("--read-only", action="store_true", help="disable all mutating features")
    parser.add_argument("--config", metavar="PATH", help="path of the config file")
    parser.add_argument("--audit-dir", metavar="DIR", help="directory of the audit repository")
    parser.add_argument("--lang", help="display language for this run")
    parser.add_argument("--tz", help="display time zone for this run (IANA name or 'local')")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    build_parser().parse_args(argv)
    return 0


if __name__ == "__main__":
    sys.exit(main())
