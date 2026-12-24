"""Gate 2: is the state still the same, what would be called, would it work (§3.3)."""

import difflib
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from botocore import xform_name
from botocore.exceptions import ParamValidationError
from botocore.validate import validate_parameters
from pydantic import ValidationError

from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.aws.context import AwsContext
from aws_ops_pane.aws.errors import iam_action, map_exception
from aws_ops_pane.aws.fetcher import fetch_current
from aws_ops_pane.core.adapter import ResourceAdapter
from aws_ops_pane.core.errors import AppError, AuthExpiredError, AwsApiError
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.mutator import (
    CREATE,
    DELETE,
    UPDATE,
    Issue,
    Mutator,
    Operation,
    Plan,
    Spec,
)
from aws_ops_pane.core.normalize import fingerprint
from aws_ops_pane.core.registry import AdapterRegistry
from aws_ops_pane.mutation.document import (
    Problem,
    Target,
    Template,
    dump_yaml,
    locate,
    render_template,
    spec_data,
)

log = logging.getLogger(__name__)

_ASSUMED_ROLE = re.compile(r"^arn:[^:]+:sts::\d+:assumed-role/([^/]+)/")
_ENCODED = re.compile(r"\s*Encoded authorization failure message: \S+")


class Precheck(StrEnum):
    """What is known about an operation before it runs (MUT-08)."""

    DRY_RUN_OK = "dry-run-ok"
    POLICY_OK = "policy-ok"
    PARAMS_OK = "params-ok"
    SKIPPED = "skipped"
    """It needs the id of a resource that does not exist yet."""
    POLICY_DENIED = "policy-denied"
    """The simulation says no. It can be wrong, so this only warns."""
    FAILED = "failed"


class InvalidChangeError(AppError):
    """The document is well-formed but asks for something impossible."""

    def __init__(self, problems: Sequence[Problem]) -> None:
        super().__init__("; ".join(problem.text() for problem in problems))
        self.problems = list(problems)


class StaleError(AppError):
    """Somebody else changed or deleted the resource in the meantime (MUT-06)."""


@dataclass(frozen=True, slots=True)
class CheckedOperation:
    operation: Operation
    precheck: Precheck
    detail: str = ""


@dataclass(frozen=True, slots=True)
class Proposal:
    """A change that passed gate 2, ready to be shown and confirmed."""

    template: Template
    request: str
    """The document as the user wrote it."""
    current: Resource | None
    """None if the resource is to be created."""
    name: str | None
    desired: Spec
    scope: tuple[ResourceKey, ...]
    operations: tuple[CheckedOperation, ...]
    warnings: tuple[str, ...]
    diff: str

    @property
    def blocked(self) -> bool:
        return any(item.precheck is Precheck.FAILED for item in self.operations)

    @property
    def destructive(self) -> bool:
        return any(item.operation.destructive for item in self.operations)

    @property
    def confirmation(self) -> str:
        """What to type to confirm: the id, or something shorter than an ARN."""
        key_id = self.template.target.id
        if key_id and not key_id.startswith("arn:"):
            return key_id
        return self.name or key_id.rpartition("/")[2]


def adapter_and_mutator(
    registry: AdapterRegistry, type_id: str, action: str
) -> tuple[ResourceAdapter, Mutator[Any]]:
    adapter = registry.get(type_id)
    if adapter is None or adapter.mutator is None or action not in adapter.mutator.actions:
        raise AppError(t("mutation.unsupported", type=type_id, action=action))
    return adapter, adapter.mutator


class Gate:
    """The checks that need AWS."""

    def __init__(
        self, registry: AdapterRegistry, clients: ClientFactory, context: AwsContext
    ) -> None:
        self._registry = registry
        self._clients = clients
        self._context = context

    def fetch(self, keys: Iterable[ResourceKey]) -> dict[ResourceKey, Resource]:
        return fetch_current(self._registry, self._clients, self._context, keys)

    def start(self, key: ResourceKey, action: str, graph: ResourceGraph) -> Template:
        """The document to edit, made from the present state (MUT-01)."""
        adapter, mutator = adapter_and_mutator(self._registry, key.type_id, action)
        current = self.fetch([key]).get(key)
        if current is None:
            raise AppError(t("mutation.gone", id=key.id))
        target = Target(
            key.id, self._context.account_id, self._context.region, fingerprint(adapter, current)
        )
        spec = _to_spec(mutator, current, graph)
        return render_template(key.type_id, action, target, spec, mutator.notes(current))

    def start_create(self, type_id: str, near: Resource | None, graph: ResourceGraph) -> Template:
        """The document for a new resource (MUT-02)."""
        _, mutator = adapter_and_mutator(self._registry, type_id, CREATE)
        target = Target("", self._context.account_id, self._context.region, "")
        return render_template(type_id, CREATE, target, mutator.blank(near, graph))

    def current(self, template: Template) -> Resource:
        """The present state, if it is still the one the template was made from."""
        key = ResourceKey(template.kind, template.target.id)
        adapter, _ = adapter_and_mutator(self._registry, key.type_id, template.action)
        current = self.fetch([key]).get(key)
        if current is None:
            raise StaleError(t("mutation.gone", id=key.id))
        if fingerprint(adapter, current) != template.target.fingerprint:
            raise StaleError(t("mutation.stale", id=key.id))
        return current

    def prepare(
        self, template: Template, desired: Spec, request: str, graph: ResourceGraph
    ) -> Proposal:
        """Raises ``StaleError`` or ``InvalidChangeError``. No operations means no change."""
        _, mutator = adapter_and_mutator(self._registry, template.kind, template.action)
        action = template.action
        current = None if action == CREATE else self.current(template)
        old = template.spec if current is None else _to_spec(mutator, current, graph)
        issues: Sequence[Issue]
        if current is None or action == UPDATE:
            try:
                desired = mutator.resolve(current, desired, graph)
            except ValueError as exc:
                raise InvalidChangeError([Problem(str(exc), ("spec",))]) from exc
            issues = mutator.validate(old, desired, graph)
        else:
            desired = old
            issues = mutator.check(action, current, graph)
        errors = [issue for issue in issues if issue.severity == "error"]
        if errors:
            raise InvalidChangeError(locate(request, map(_problem, errors)))
        if current is None:
            plan = mutator.plan_create(desired)
        else:
            plan = mutator.plan(action, current, old, desired)
        return Proposal(
            template=template,
            request=request,
            current=current,
            name=mutator.new_name(desired) if current is None else current.name,
            desired=desired,
            scope=() if current is None else tuple(mutator.scope(current, plan)),
            operations=self._check_all(plan, current),
            warnings=tuple(issue.message for issue in issues if issue.severity == "warning"),
            diff=spec_diff(None if current is None else old, None if action == DELETE else desired),
        )

    # ------------------------------------------------------------------ single operations

    def _check_all(self, plan: Plan, current: Resource | None) -> tuple[CheckedOperation, ...]:
        checked = [self._check(operation) for operation in plan.operations]
        unsure = [item.operation for item in checked if item.precheck is Precheck.PARAMS_OK]
        decisions = self._simulate(unsure, current.arn if current else None) if unsure else {}
        return tuple(
            CheckedOperation(item.operation, decisions[action])
            if item.precheck is Precheck.PARAMS_OK
            and (action := iam_action(item.operation.service, item.operation.api)) in decisions
            else item
            for item in checked
        )

    def _check(self, operation: Operation) -> CheckedOperation:
        client = self._clients.client(operation.service)
        shape = client.meta.service_model.operation_model(operation.api).input_shape
        try:
            validate_parameters(operation.params, shape)
        except ParamValidationError as exc:
            return CheckedOperation(operation, Precheck.FAILED, str(exc))
        if operation.needs_id:
            return CheckedOperation(operation, Precheck.SKIPPED)
        if "DryRun" not in shape.members:
            return CheckedOperation(operation, Precheck.PARAMS_OK)
        try:
            getattr(client, xform_name(operation.api))(**operation.params, DryRun=True)
        except Exception as exc:
            error = map_exception(exc, service=operation.service)
            if isinstance(error, AuthExpiredError):
                raise error from exc
            if isinstance(error, AwsApiError) and error.code == "DryRunOperation":
                return CheckedOperation(operation, Precheck.DRY_RUN_OK)
            return CheckedOperation(operation, Precheck.FAILED, _ENCODED.sub("", str(error)))
        return CheckedOperation(operation, Precheck.FAILED, t("mutation.dry_run_ignored"))

    def _simulate(self, operations: Sequence[Operation], arn: str | None) -> dict[str, Precheck]:
        """Ask IAM about calls that have no DryRun. Best effort: it needs its own permission."""
        if arn is None:
            return {}
        actions = sorted({iam_action(item.service, item.api) for item in operations})
        try:
            iam = self._clients.client("iam")
            source = self._context.caller_arn
            role = _ASSUMED_ROLE.match(source)
            if role is not None:
                source = str(iam.get_role(RoleName=role.group(1))["Role"]["Arn"])
            response = iam.simulate_principal_policy(
                PolicySourceArn=source, ActionNames=actions, ResourceArns=[arn]
            )
        except Exception as exc:
            error = map_exception(exc, service="iam")
            if isinstance(error, AuthExpiredError):
                raise error from exc
            log.info("cannot simulate %s: %s", actions, error)
            return {}
        return {
            str(result["EvalActionName"]): _decision(result)
            for result in response.get("EvaluationResults", [])
        }


def _to_spec(mutator: Mutator[Any], res: Resource, graph: ResourceGraph) -> Spec:
    try:
        spec: Spec = mutator.to_spec(res, graph)
    except ValidationError as exc:  # AWS holds something that our rules do not allow
        raise AppError(t("mutation.not_representable", id=res.key.id, message=str(exc))) from exc
    return spec


def _decision(result: Mapping[str, Any]) -> Precheck:
    if result["EvalDecision"] == "allowed":
        return Precheck.POLICY_OK
    # Conditions that the simulator had no values for: the answer is a guess.
    unknown = bool(result.get("MissingContextValues"))
    return Precheck.PARAMS_OK if unknown else Precheck.POLICY_DENIED


def _problem(issue: Issue) -> Problem:
    return Problem(issue.message, ("spec", *issue.path))


def spec_diff(old: Spec | None, new: Spec | None) -> str:
    """Unified diff of the two specs, empty if they are equal (§3.4). None: no resource."""
    before, after = (
        [] if spec is None else dump_yaml(spec_data(spec)).splitlines() for spec in (old, new)
    )
    names = t("mutation.current"), t("mutation.desired")
    return "\n".join(difflib.unified_diff(before, after, *names, lineterm=""))
