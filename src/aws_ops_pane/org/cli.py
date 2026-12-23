"""The ``aws-ops-pane org`` commands (docs/specs/10-organization.md §3.1)."""

import argparse
import os
import re
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from aws_ops_pane.aws.context import (
    AwsContext,
    connect,
    find_profile,
    list_profiles,
    login_command,
)
from aws_ops_pane.config import paths
from aws_ops_pane.config.settings import Settings
from aws_ops_pane.core.errors import AppError, AuthExpiredError, ConfigError
from aws_ops_pane.core.i18n import t
from aws_ops_pane.org.definition import (
    ROOT,
    OrgDefinition,
    load_definition,
    render_template,
)
from aws_ops_pane.org.executor import Executor
from aws_ops_pane.org.inventory import Api, OrgState, read_state
from aws_ops_pane.org.journal import Journal
from aws_ops_pane.org.plan import OrgPlan, Stage, account_id, build_plan

COMMANDS = ("init", "status", "plan", "apply", "profiles")


def add_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "org", help="build and maintain a multi-account AWS organization"
    )
    commands = parser.add_subparsers(dest="org_command", required=True, metavar="COMMAND")
    helps = {
        "init": "write a starter definition file",
        "status": "show the current organization (read only)",
        "plan": "show what 'apply' would do (read only)",
        "apply": "apply the definition after confirmation",
        "profiles": "print AWS CLI profiles for the defined assignments",
    }
    for name in COMMANDS:
        command = commands.add_parser(name, help=helps[name], description=helps[name])
        if name != "init":
            # SUPPRESS keeps a value given before "org" when the option is not repeated here.
            command.add_argument("--profile", default=argparse.SUPPRESS, help="AWS profile name")
        if name != "status":
            command.add_argument("-f", "--file", metavar="FILE", help="definition file")
        if name in ("plan", "apply"):
            command.add_argument(
                "--stage",
                action="append",
                choices=[stage.value for stage in Stage],
                help="limit to a stage (repeatable)",
            )
        if name == "apply":
            command.add_argument(
                "--confirm", metavar="ID", help="management account ID, instead of the prompt"
            )
        if name == "init":
            command.add_argument("--management-account-id", required=True, metavar="ID")
            command.add_argument(
                "--email", required=True, help="base address; accounts use name+suffix@domain"
            )
        if name == "profiles":
            command.add_argument("--sso-session", required=True, metavar="NAME")


def run(
    args: argparse.Namespace,
    settings: Settings,
    environment: Mapping[str, str],
    *,
    ask: Callable[[str], str] = input,
) -> int:
    """Run one org command. Returns the exit code."""
    try:
        if args.org_command == "init":
            return _init(args)
        return _with_aws(args, settings, environment, ask)
    except ConfigError as exc:
        print(f"aws-ops-pane: {exc}", file=sys.stderr)
        return 2
    except AppError as exc:
        print(f"aws-ops-pane: {exc}", file=sys.stderr)
        return 1


def _definition_path(args: argparse.Namespace) -> Path:
    if args.file:
        return Path(args.file).expanduser()
    return paths.config_file().parent / "org.yaml"


def _init(args: argparse.Namespace) -> int:
    path = _definition_path(args)
    text = render_template(args.management_account_id, args.email)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as stream:
            stream.write(text)
        path.chmod(0o600)
    except FileExistsError as exc:
        raise ConfigError(t("org.error.exists", path=path)) from exc
    except OSError as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    print(t("org.init.written", path=path))
    return 0


def _with_aws(
    args: argparse.Namespace,
    settings: Settings,
    environment: Mapping[str, str],
    ask: Callable[[str], str],
) -> int:
    definition: OrgDefinition | None = None
    source = ""
    if args.org_command != "status":
        definition, source = load_definition(_definition_path(args))
    # Only explicit choices: a remembered profile must not reach the whole organization.
    name = args.profile or environment.get("AWS_PROFILE")
    if not name:
        raise ConfigError(t("org.error.no_profile"))
    profile = find_profile(name)
    region = (
        definition.home_region
        if definition is not None
        else args.region
        or environment.get("AWS_REGION")
        or environment.get("AWS_DEFAULT_REGION")
        or profile.region
    )
    if not region:
        raise ConfigError(t("org.error.no_region"))
    try:
        clients, context = connect(profile, region, settings, read_only=args.read_only)
    except AuthExpiredError as exc:
        login = login_command(profile, settings)
        hint = " ".join(login.argv) if login is not None else ""
        raise AppError(t("org.error.login", reason=exc, command=hint)) from exc
    if definition is not None and context.account_id != definition.management_account_id:
        raise AppError(
            t(
                "org.error.wrong_account",
                actual=context.account_id,
                expected=definition.management_account_id,
            )
        )
    api = Api(clients)
    state = read_state(api, lambda section: _note(t("org.progress.reading", section=section)))
    if state.management_account_id != context.account_id:
        raise AppError(
            t(
                "org.error.not_management",
                actual=context.account_id,
                expected=state.management_account_id,
            )
        )
    _print_context(context, state)
    if definition is None:
        _print_status(state)
        return 0
    if args.org_command == "profiles":
        return _print_profiles(definition, state, args.sso_session)
    plan = build_plan(definition, state, [Stage(value) for value in args.stage or ()])
    _print_plan(plan)
    if args.org_command == "plan":
        return 1 if plan.problems else 0
    return _apply(args, settings, context, api, definition, source, state, plan, ask)


def _note(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def _print_context(context: AwsContext, state: OrgState) -> None:
    label = f" ({context.account_label})" if context.account_label else ""
    _note(
        t(
            "org.context",
            profile=context.profile,
            account=f"{context.account_id}{label}",
            region=context.region,
            organization=state.organization_id,
        )
    )


def _print_status(state: OrgState) -> None:
    print(ROOT)
    _print_accounts(state, ROOT, "  ")
    for path in state.ous:
        depth = path.count("/") + 1
        enabled = state.baseline_on(path)
        suffix = f"  [baseline {enabled[1]}]" if enabled is not None else ""
        print(f"{'  ' * depth}{path.rpartition('/')[2]}/{suffix}")
        _print_accounts(state, path, "  " * (depth + 1))
    zone = state.landing_zone
    print()
    if zone is None:
        print(t("org.status.no_landing_zone"))
    else:
        regions = ", ".join(zone.manifest.get("governedRegions", []))
        print(
            t(
                "org.status.landing_zone",
                version=zone.version,
                status=zone.status,
                drift=zone.drift or "-",
                regions=regions,
            )
        )
    custom = [policy.name for policy in state.policies.values() if policy.custom]
    print(t("org.status.policies", names=", ".join(custom) or "-"))
    print(t("org.status.trusted", names=", ".join(sorted(state.trusted_services)) or "-"))
    idc = state.identity_center
    if idc is None:
        print(t("org.status.no_identity_center"))
        return
    print(t("org.status.permission_sets", names=", ".join(idc.permission_sets) or "-"))
    for group in idc.groups.values():
        print(t("org.status.group", name=group.name, members=len(group.member_ids)))


def _print_accounts(state: OrgState, ou: str, indent: str) -> None:
    for account in state.accounts:
        if account.ou == ou:
            status = "" if account.active else f"  [{account.status}]"
            print(f"{indent}{account.name}  {account.id}{status}")


def _print_plan(plan: OrgPlan) -> None:
    stage: Stage | None = None
    for index, step in enumerate(plan.steps, start=1):
        if step.stage is not stage:
            stage = step.stage
            print(f"\n[{stage}]")
        marks = "".join(f"  !{t(f'org.mark.{mark}')}" for mark in step.marks)
        print(f"{index:3}. {step.summary}{marks}")
    print()
    if plan.steps:
        print(t("org.plan.count", count=len(plan.steps)))
    elif not plan.problems:
        print(t("org.plan.none"))
    if plan.unmanaged:
        print(t("org.plan.unmanaged"))
        for item in plan.unmanaged:
            print(f"  - {item}")
    if plan.problems:
        print(t("org.plan.problems"))
        for problem in plan.problems:
            print(f"  x [{problem.stage}] {problem.message}")
    sys.stdout.flush()


def _apply(
    args: argparse.Namespace,
    settings: Settings,
    context: AwsContext,
    api: Api,
    definition: OrgDefinition,
    source: str,
    state: OrgState,
    plan: OrgPlan,
    ask: Callable[[str], str],
) -> int:
    if plan.problems:
        raise AppError(t("org.error.blocked"))
    if not plan.steps:
        return 0
    if context.read_only:
        raise AppError(t("org.error.read_only"))
    answer = args.confirm
    if answer is None:
        try:
            answer = ask(t("org.apply.prompt", account=context.account_id))
        except EOFError:
            answer = ""
    if answer.strip() != context.account_id:
        raise AppError(t("org.error.not_confirmed"))
    audit_dir = Path(args.audit_dir).expanduser() if args.audit_dir else None
    journal = Journal(
        audit_dir or settings.audit.resolved_dir(),
        {
            "profile": context.profile,
            "account_id": context.account_id,
            "region": context.region,
            "caller_arn": context.caller_arn,
        },
        source,
        plan.steps,
    )
    print(t("org.apply.record", path=journal.directory))
    executor = Executor(api, definition, state, progress=_note)
    total = len(plan.steps)
    for index, step in enumerate(plan.steps, start=1):
        print(f"[{index}/{total}] {step.summary}", flush=True)
        try:
            executor.run(step)
        except AppError as exc:
            journal.step_finished(index, "failed", str(exc))
            journal.finish("partial" if index > 1 else "failed")
            raise AppError(t("org.error.step", index=index, total=total, reason=exc)) from exc
        except BaseException as exc:  # Ctrl+C or a bug: leave a truthful record, then re-raise
            journal.step_finished(index, "unknown", type(exc).__name__)
            journal.finish("interrupted")
            raise
        journal.step_finished(index, "success")
    journal.finish("success")
    print(t("org.apply.done", count=total))
    return 0


def _print_profiles(definition: OrgDefinition, state: OrgState, sso_session: str) -> int:
    """Only config text goes to stdout, so that it can be copied or appended as it is."""
    idc = definition.identity_center
    wanted = {
        re.sub(r"[^a-z0-9]+", "-", f"{name}-{item.permission_set}".lower()): (
            name,
            item.permission_set,
        )
        for item in (idc.assignments if idc is not None else ())
        for name in item.accounts
    }
    existing = {
        profile.name: (profile.sso_session, profile.account_id, profile.role_name)
        for profile in list_profiles()
    }
    names = {target: name for name, target in existing.items()}
    blocks: list[str] = []
    notes: list[str] = []
    for slug, (account, role) in sorted(wanted.items()):
        identifier = account_id(account, definition, state)
        if identifier is None:
            notes.append(t("org.profiles.no_account", profile=slug, account=account))
            continue
        target = (sso_session, identifier, role)
        settings = {
            "sso_session": sso_session,
            "sso_account_id": identifier,
            "sso_role_name": role,
            "region": definition.home_region,
        }
        # A second section with the same name makes botocore reject the whole file.
        if target in names:
            notes.append(t("org.profiles.configured", profile=names[target]))
        elif slug in existing:
            values = ", ".join(f"{key} = {value}" for key, value in settings.items())
            notes.append(t("org.profiles.conflict", profile=slug, settings=values))
        else:
            lines = [_heading(f"[profile {slug}]"), *(f"{k} = {v}" for k, v in settings.items())]
            blocks.append("\n".join(lines) + "\n")
    if blocks:
        _note(f"\n{t('org.profiles.begin'):-<72}\n")
        print("\n".join(blocks), flush=True)
        _note(f"{t('org.profiles.end'):-<72}")
    else:
        _note(f"\n{t('org.profiles.none')}")
    for note in notes:
        _note(note)
    return 0


def _heading(text: str) -> str:
    """Colored on a terminal only: escape codes must never reach the config file."""
    if sys.stdout.isatty() and not os.environ.get("NO_COLOR"):
        return f"\x1b[1;36m{text}\x1b[0m"
    return text
