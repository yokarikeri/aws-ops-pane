"""Command line entry point (docs/specs/07-config.md §3.4)."""

import argparse
import logging
import os
import sys
from collections.abc import Sequence
from logging.handlers import RotatingFileHandler
from pathlib import Path

from aws_ops_pane import __version__, doctor
from aws_ops_pane.config import paths
from aws_ops_pane.config.settings import load_settings
from aws_ops_pane.config.startup import CliArgs, resolve_startup
from aws_ops_pane.config.state import load_state
from aws_ops_pane.core import i18n, timefmt
from aws_ops_pane.core.errors import ConfigError
from aws_ops_pane.mutation import cli as change_cli
from aws_ops_pane.org import cli as org_cli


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
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    commands.add_parser("doctor", help="check the environment and the config file")
    change_cli.add_parsers(commands)
    org_cli.add_parser(commands)
    return parser


def parse_args(argv: Sequence[str] | None) -> CliArgs:
    return _cli_args(build_parser().parse_args(argv))


def _cli_args(namespace: argparse.Namespace) -> CliArgs:
    return CliArgs(
        profile=namespace.profile,
        region=namespace.region,
        read_only=namespace.read_only,
        config=namespace.config,
        audit_dir=namespace.audit_dir,
        lang=namespace.lang,
        tz=namespace.tz,
    )


def setup_logging() -> None:
    """Log to a rotating file; stdout belongs to the TUI.

    botocore is kept at WARNING: its debug output can contain request details (CTX-10).
    """
    path = paths.log_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO)
    for noisy in ("botocore", "boto3", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _doctor(args: CliArgs) -> int:
    """Runs before the config file is needed: it may be what is broken."""
    language = args.lang or load_state(paths.state_file()).ui.language
    if language in i18n.available_languages():
        i18n.set_language(language)
    audit_dir = Path(args.audit_dir).expanduser() if args.audit_dir else None
    return doctor.run(paths.config_file(args.config), audit_dir, os.environ)


def main(argv: Sequence[str] | None = None) -> int:
    namespace = build_parser().parse_args(argv)
    args = _cli_args(namespace)
    if namespace.command == "doctor":
        return _doctor(args)
    try:
        settings = load_settings(paths.config_file(args.config))
        startup = resolve_startup(args, os.environ, load_state(paths.state_file()), settings)
    except ConfigError as exc:
        print(f"aws-ops-pane: configuration error\n{exc}", file=sys.stderr)
        return 2
    setup_logging()
    i18n.set_language(startup.language)
    timefmt.set_timezone(startup.timezone)
    timefmt.set_datetime_format(settings.ui.datetime_format)

    if namespace.command == "org":
        return org_cli.run(namespace, settings, os.environ)

    from aws_ops_pane import resources  # noqa: F401  (registers the adapters)
    from aws_ops_pane.core.registry import registry

    if namespace.command in change_cli.COMMANDS:
        return change_cli.run(namespace, settings, os.environ, registry)

    # Imported late so that nothing else pays for Textual.
    from aws_ops_pane.tui.app import OpsPaneApp
    from aws_ops_pane.tui.runner import run
    from aws_ops_pane.tui.services import AwsServices

    audit_dir = Path(args.audit_dir).expanduser() if args.audit_dir else None
    return run(OpsPaneApp(AwsServices(settings, registry, audit_dir), startup))


if __name__ == "__main__":
    sys.exit(main())
