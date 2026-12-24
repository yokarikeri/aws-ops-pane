"""``aws-ops-pane plan`` and ``apply``: a change document without the UI (MUT-17)."""

import argparse
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from aws_ops_pane.audit.record import ChangeStatus
from aws_ops_pane.aws.context import AwsContext, connect, find_profile, login_command
from aws_ops_pane.aws.fetcher import load_graph
from aws_ops_pane.config import paths
from aws_ops_pane.config.settings import Settings
from aws_ops_pane.core.errors import AppError, AuthExpiredError, ConfigError
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import ResourceKey
from aws_ops_pane.core.mutator import CREATE, Operation
from aws_ops_pane.core.registry import AdapterRegistry
from aws_ops_pane.mutation.document import Request, check_document, read_request
from aws_ops_pane.mutation.executor import Outcome
from aws_ops_pane.mutation.gates import Proposal
from aws_ops_pane.mutation.service import ChangeService

COMMANDS = ("plan", "apply")


def add_parsers(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    helps = {
        "plan": "show what a change document would do (changes nothing)",
        "apply": "apply a change document after confirmation",
    }
    for name in COMMANDS:
        command = subparsers.add_parser(name, help=helps[name], description=helps[name])
        command.add_argument(
            "-f", "--file", metavar="FILE", required=True, help="such as a recorded request.yaml"
        )
        # SUPPRESS keeps a value given before the command when it is not repeated here.
        for option, metavar in (("--profile", "NAME"), ("--region", "REGION")):
            command.add_argument(option, metavar=metavar, default=argparse.SUPPRESS)
        if name == "apply":
            command.add_argument("--audit-dir", metavar="DIR", default=argparse.SUPPRESS)
            command.add_argument(
                "--yes", action="store_true", help="do not ask (refused for protected profiles)"
            )


def run(
    args: argparse.Namespace,
    settings: Settings,
    environment: Mapping[str, str],
    registry: AdapterRegistry,
    *,
    ask: Callable[[str], str] | None = None,
) -> int:
    """0: done or nothing to do, 1: failed or refused, 2: wrong usage or configuration."""
    try:
        return _run(args, settings, environment, registry, ask or input)
    except ConfigError as exc:
        print(f"aws-ops-pane: {exc}", file=sys.stderr)
        return 2
    except AppError as exc:
        print(f"aws-ops-pane: {exc}", file=sys.stderr)
        return 1


def _note(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def _read(path: Path) -> Request:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    try:
        return read_request(text)
    except AppError as exc:
        raise ConfigError(f"{path}: {exc}") from exc


def _run(
    args: argparse.Namespace,
    settings: Settings,
    environment: Mapping[str, str],
    registry: AdapterRegistry,
    ask: Callable[[str], str],
) -> int:
    request = _read(Path(args.file).expanduser())
    # Only explicit choices: what the UI remembers must not decide where a script writes.
    name = args.profile or environment.get("AWS_PROFILE")
    if not name:
        raise ConfigError(t("cli.no_profile"))
    if args.region and args.region != request.region:
        raise ConfigError(t("cli.wrong_region", actual=args.region, expected=request.region))
    profile = find_profile(name)
    try:
        clients, context = connect(profile, request.region, settings, read_only=args.read_only)
        if context.account_id != request.account_id:
            values = {"actual": context.account_id, "expected": request.account_id}
            raise AppError(t("cli.wrong_account", **values))
        if args.command == "apply" and args.yes and context.protected:
            raise AppError(t("cli.yes_protected", profile=name))
        audit_dir = Path(args.audit_dir).expanduser() if args.audit_dir else None
        changes = ChangeService(
            registry,
            clients,
            context,
            settings,
            audit_dir=audit_dir or settings.audit.resolved_dir(),
            drafts_dir=paths.drafts_dir(),
            environ=environment,
        )
        _print_context(context)
        _note(t("change.reading"))
        workers = settings.aws.max_concurrency
        graph = load_graph(registry, clients, context, max_workers=workers)
        proposal = _propose(changes, request, graph)
        _print_proposal(proposal)
        if not proposal.operations:
            return 0
        if proposal.blocked:
            return 1
        if args.command == "plan":
            return 0
        if not args.yes and not _confirmed(proposal, context, ask):
            raise AppError(t("cli.not_confirmed"))
        return _apply(changes, proposal, graph)
    except AuthExpiredError as exc:
        login = login_command(profile, settings)
        hint = " ".join(login.argv) if login is not None else ""
        raise AppError(t("org.error.login", reason=exc, command=hint)) from exc


def _propose(changes: ChangeService, request: Request, graph: ResourceGraph) -> Proposal:
    creating = request.action == CREATE
    key = None if creating else ResourceKey(request.kind, request.target_id)
    template, text = changes.start_request(request, key, graph)
    desired, problems = check_document(text, template)
    if desired is None:
        # Without line numbers: they would be those of the document made from the file.
        lines = (f"{'.'.join(map(str, item.path))}: {item.message}" for item in problems)
        raise AppError("\n".join(lines))
    return changes.prepare(template, desired, text, graph)


def _print_context(context: AwsContext) -> None:
    account = context.account_id
    if context.account_label:
        account += f" ({context.account_label})"
    _note(f"{context.profile} | {account} | {context.region}")


def _print_proposal(proposal: Proposal) -> None:
    template = proposal.template
    names = dict.fromkeys(filter(None, (proposal.name, template.target.id)))
    print(f"{t(f'action.on.{template.action}')} {template.kind} {' '.join(names)}\n")
    if not proposal.operations:
        print(t("change.nothing"), flush=True)
        return
    for warning in proposal.warnings:
        print(f"! {warning}")
    if proposal.diff:
        print(f"{proposal.diff}\n")
    print(t("change.plan", count=len(proposal.operations)))
    for index, item in enumerate(proposal.operations, start=1):
        operation = item.operation
        print(f"{index:3}. {operation.service}:{operation.api}  [{item.precheck}]")
        print(f"     {operation.summary}")
        if item.detail:
            print(f"     {item.detail}")
    if proposal.blocked:
        print(t("change.blocked"))
    sys.stdout.flush()


def _confirmed(proposal: Proposal, context: AwsContext, ask: Callable[[str], str]) -> bool:
    """Gate 3, with the same rules as in the UI (MUT-10)."""
    typing = context.protected or proposal.destructive
    expected = proposal.confirmation
    prompt = t("cli.type_to_confirm", text=expected) if typing else t("cli.confirm")
    try:
        answer = ask(prompt).strip()
    except EOFError:
        return False
    return answer == expected if typing else answer.casefold() in ("y", "yes")


def _apply(changes: ChangeService, proposal: Proposal, graph: ResourceGraph) -> int:
    def progress(index: int, total: int, operation: Operation) -> None:
        api = f"{operation.service}:{operation.api}"
        _note(t("change.applying_one", index=index, total=total, api=api))

    outcome: Outcome = changes.apply(proposal, graph, progress)
    print(t(f"change.status.{outcome.status}"))
    for item in outcome.record.operations:
        error = f"  {item.error}" if item.error else ""
        result = t(f"change.result.{item.result}")
        print(f"{item.index:3}. {item.service}:{item.api}  {result}{error}")
    for warning in outcome.warnings:
        print(f"! {warning}")
    print(t("cli.recorded", id=outcome.record.change_id, path=changes.audit_dir), flush=True)
    return 0 if outcome.status is ChangeStatus.SUCCESS else 1
