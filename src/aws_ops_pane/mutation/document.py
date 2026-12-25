"""The change document: rendering, parsing, gate 1 (docs/specs/04-mutation.md §3.1, §3.3)."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from io import StringIO
from typing import Any

from pydantic import ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.error import MarkedYAMLError, YAMLError
from ruamel.yaml.resolver import BaseResolver
from ruamel.yaml.scalarstring import DoubleQuotedScalarString

from aws_ops_pane.core.change import repeat_change
from aws_ops_pane.core.errors import AppError
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.mutator import CREATE, Path, Spec, SpecField

API_VERSION = "aws-ops-pane/v1"
_ERRORS_BEGIN = "# ==== aws-ops-pane: "
_ERRORS_END = "# ==== aws-ops-pane: end ===="
_TARGET_FIELDS = ("id", "account_id", "region", "fingerprint")
_NEW_TARGET_FIELDS = ("account_id", "region")


@dataclass(frozen=True, slots=True)
class Target:
    id: str
    """Empty for a resource that is to be created. So is the fingerprint."""
    account_id: str
    region: str
    fingerprint: str
    """The state when the template was generated."""


@dataclass(frozen=True, slots=True)
class Template:
    """A change document as handed to the user."""

    kind: str
    action: str
    target: Target
    spec: Spec
    """The state the template shows."""
    text: str
    notes: Mapping[str, Sequence[str]] = field(default_factory=dict)
    """More comment lines, by field of the spec."""

    def header(self) -> dict[str, Any]:
        """Everything but the spec. None of it may be edited."""
        names = _NEW_TARGET_FIELDS if self.action == CREATE else _TARGET_FIELDS
        target = {name: getattr(self.target, name) for name in names}
        return {
            "apiVersion": API_VERSION,
            "kind": self.kind,
            "action": self.action,
            "target": target,
        }


@dataclass(frozen=True, slots=True)
class Problem:
    """Why a document cannot be used."""

    message: str
    path: Path = ()
    """From the top of the document, so usually starting with ``spec``."""
    line: int | None = None
    """1-based, not counting an embedded error block."""

    def text(self, shift: int = 0) -> str:
        place = t("mutation.line", line=self.line + shift) if self.line is not None else ""
        parts = (place, _path_text(self.path), " ".join(self.message.split()))
        return ": ".join(part for part in parts if part)


def _path_text(path: Path) -> str:
    text = ""
    for part in path:
        text += f"[{part}]" if isinstance(part, int) else f".{part}" if text else part
    return text


# --------------------------------------------------------------------------- YAML


class _TextResolver(BaseResolver):
    """Resolves every scalar to text: no numbers, booleans, dates or nulls."""

    processing_version = (1, 2)

    def __init__(self, version: Any = None, loader: Any = None, loadumper: Any = None) -> None:
        super().__init__(loader or loadumper)


def _yaml() -> YAML:
    yaml = YAML(typ="rt", pure=True)
    yaml.Resolver = _TextResolver
    yaml.width = 1_000_000
    yaml.allow_unicode = True
    yaml.indent(mapping=2, sequence=4, offset=2)
    return yaml


def _scalar(text: str) -> str:
    """Quote what would be invisible or would not survive as a plain or single-quoted text."""
    return text if text and text.isprintable() else DoubleQuotedScalarString(text)


def _texts(value: Any) -> Any:
    """Prepare plain data for the dumper: scalars as text, empty containers as nothing."""
    if isinstance(value, Mapping):
        return {_scalar(str(k)): _texts(item) for k, item in value.items()} or ""
    if isinstance(value, list | tuple):
        return [_texts(item) for item in value] or ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return _scalar(str(value))


def dump_yaml(data: Mapping[str, Any]) -> str:
    """Block style YAML in which every scalar is meant to be read as text."""
    stream = StringIO()
    _yaml().dump(_texts(data), stream)
    lines = stream.getvalue().splitlines()
    # The dumper writes an empty plain scalar as "key:" followed by a space.
    return "".join(f"{line.rstrip()}\n" for line in lines)


def spec_data(spec: Spec) -> dict[str, Any]:
    """What cannot be edited comes first."""
    data = spec.model_dump(mode="json", exclude_none=True)

    def editable(name: str) -> bool:
        info = spec.field_info(name)
        return info is None or not info.read_only

    return {name: data[name] for name in sorted(data, key=editable)}


# --------------------------------------------------------------------------- rendering


def _comment(text: str) -> list[str]:
    return [f"# {line}".rstrip() for line in text.splitlines()]


def _field(name: str, value: Any, comments: Sequence[str], *, read_only: bool) -> list[str]:
    lines = dump_yaml({name: value}).splitlines()
    mark = t("mutation.readonly") if read_only else ""
    if len(lines) == 1 and len(comments) == 1 and not isinstance(value, dict | list):
        return [f"{lines[0]}  # {f'{mark} {comments[0]}'.strip()}"]
    if mark:
        lines[0] += f"  # {mark}"
    return [*_comment("\n".join(comments)), *lines]


def _info(template: Template, name: str) -> SpecField | None:
    """None for a field that the spec does not have, too: a request may contain anything."""
    known = name in type(template.spec).model_fields
    return template.spec.field_info(name) if known else None


def _left_out(items: Sequence[str]) -> list[str]:
    return [t("mutation.left_out"), *(f"  {item}" for item in items)] if items else []


def _render(
    template: Template,
    data: Mapping[str, Any],
    left_out: Mapping[str, Sequence[str]] | None = None,
) -> str:
    lines = _comment(t("mutation.header"))
    for name, value in template.header().items():
        lines += _field(name, value, (), read_only=name in ("action", "target"))
    lines.append("spec:")
    for name, value in data.items():
        info = _info(template, name)
        comments = [
            *(t(info.comment).splitlines() if info else ()),
            *template.notes.get(name, ()),
            *_left_out((left_out or {}).get(name, ())),
        ]
        read_only = bool(info and info.read_only) and template.action != CREATE
        lines += [f"  {x}" for x in _field(name, value, comments, read_only=read_only)]
    return "\n".join(lines) + "\n"


def render_template(
    kind: str,
    action: str,
    target: Target,
    spec: Spec,
    notes: Mapping[str, Sequence[str]] | None = None,
) -> Template:
    """The document to edit (MUT-01)."""
    template = Template(kind, action, target, spec, "", notes or {})
    return replace(template, text=_render(template, spec_data(spec)))


def render_request(template: Template, request: Request) -> str:
    """The document for ``template`` with the wishes of ``request`` filled in (MUT-16).

    What cannot be edited, and what the request does not mention, stays as it is now. With
    ``request.before``, so does everything that the change did not touch.
    """
    if template.action == CREATE:
        return _render(template, request.spec)
    current = spec_data(template.spec)
    if request.before is not None:
        spec = type(template.spec)
        return _render(template, *repeat_change(spec, request.before, request.spec, current))
    data = {}
    for name in dict.fromkeys((*current, *request.spec)):
        info = _info(template, name)
        if name not in request.spec or (info is not None and info.read_only):
            if name in current:
                data[name] = current[name]
            continue
        value = request.spec[name]
        # An empty container has no type in YAML.
        empty = value == "" and isinstance(current.get(name), dict | list)
        data[name] = type(current[name])() if empty else value
    return _render(template, data)


# --------------------------------------------------------------------------- parsing


def _load(text: str) -> tuple[CommentedMap | None, list[Problem]]:
    try:
        root = _yaml().load(text)
    except MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        detail = ", ".join(str(part) for part in (exc.context, exc.problem) if part)
        message = t("mutation.error.syntax", message=detail)
        return None, [Problem(message, line=mark.line + 1 if mark is not None else None)]
    except (YAMLError, ValueError, NotImplementedError, RecursionError) as exc:
        return None, [Problem(t("mutation.error.syntax", message=str(exc)))]
    if not isinstance(root, CommentedMap):
        return None, [Problem(t("mutation.error.mapping"))]
    return root, []


def _line_of(root: Any, path: Path) -> int | None:
    """The line of ``path``, or of the closest parent that is in the document."""
    line = None
    node = root
    for part in path:
        if isinstance(node, CommentedMap) and part in node:
            line = node.lc.key(part)[0] + 1
        elif isinstance(node, CommentedSeq) and isinstance(part, int) and part < len(node):
            line = node.lc.item(part)[0] + 1
        else:
            break
        node = node[part]
    return line


class _UnsupportedError(Exception):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.path = path


def _plain(node: Any, path: Path = (), depth: int = 0) -> Any:
    if depth > 20:  # an alias that contains itself
        raise _UnsupportedError(path)
    if isinstance(node, CommentedMap):
        return {_plain(k, path, depth): _plain(v, (*path, k), depth + 1) for k, v in node.items()}
    if isinstance(node, CommentedSeq):
        return [_plain(item, (*path, i), depth + 1) for i, item in enumerate(node)]
    if isinstance(node, str):
        return str(node)
    raise _UnsupportedError(path)  # an explicit tag such as !!binary


@dataclass(frozen=True, slots=True)
class Request:
    """A change document from a file: what somebody wanted, whatever the state is now."""

    kind: str
    action: str
    target_id: str
    """Empty if the resource is to be created."""
    account_id: str
    region: str
    spec: Mapping[str, Any]
    before: Mapping[str, Any] | None = None
    """The spec that the change started from, if only the difference is wanted."""


def read_request(text: str) -> Request:
    """Read a stored change document without comparing it to anything (MUT-16, MUT-17)."""
    root, problems = _load(strip_errors(text))
    if root is None:
        raise AppError("\n".join(problem.text() for problem in problems))

    def fail(message: str, *path: str) -> AppError:
        return AppError(locate(text, [Problem(t(message), path)])[0].text())

    try:
        data = _plain(root)
    except _UnsupportedError as exc:
        raise AppError(Problem(t("mutation.error.text"), exc.path).text()) from exc
    if data.get("apiVersion") != API_VERSION:
        raise AppError(t("mutation.error.version", version=API_VERSION))
    target, spec = data.get("target"), data.get("spec") or {}
    for name, value in (("target", target), ("spec", spec)):
        if not isinstance(value, dict):
            raise fail("mutation.error.mapping", name)
    names = _NEW_TARGET_FIELDS if data.get("action") == CREATE else ("id", *_NEW_TARGET_FIELDS)
    for path in (("kind",), ("action",), *(("target", name) for name in names)):
        value = target.get(path[1]) if len(path) > 1 else data.get(path[0])
        if not value or not isinstance(value, str):
            raise fail("mutation.error.missing", *path)
    return Request(
        kind=data["kind"],
        action=data["action"],
        target_id=target["id"] if "id" in names else "",
        account_id=target["account_id"],
        region=target["region"],
        spec=spec,
    )


def _header_problems(data: Mapping[str, Any], template: Template) -> Iterable[Problem]:
    expected = template.header()
    for name in data:
        if name not in expected and name != "spec":
            yield Problem(t("mutation.error.unknown_field"), (str(name),))
    for name, value in expected.items():
        found = data.get(name)
        if isinstance(value, dict) and isinstance(found, dict):
            for key in dict.fromkeys((*value, *found)):
                if value.get(key) != found.get(key):
                    yield Problem(t("mutation.error.read_only"), (name, key))
        elif found != value:
            yield Problem(t("mutation.error.read_only"), (name,))


def _message(error: Any) -> str:
    """Pydantic's message, or ours where users meet it often."""
    match error["type"]:
        case "missing":
            return t("mutation.error.missing")
        case "extra_forbidden":
            return t("mutation.error.unknown_field")
        case "dict_type" | "model_type" | "model_attributes_type":
            return t("mutation.error.mapping")
        case "list_type" | "tuple_type":
            return t("mutation.error.list")
        case "string_type":
            return t("mutation.error.text")
        case "value_error":
            return str(error["ctx"]["error"])
        case _:
            return str(error["msg"])


def _spec_problems(error: ValidationError) -> Iterable[Problem]:
    for item in error.errors():
        path = tuple(part for part in item["loc"] if part != "[key]")
        yield Problem(_message(item), ("spec", *path))


def _read_only_problems(new: Spec, old: Spec) -> Iterable[Problem]:
    for name in type(old).model_fields:
        info = old.field_info(name)
        if info is not None and info.read_only and getattr(new, name) != getattr(old, name):
            yield Problem(t("mutation.error.read_only"), ("spec", name))


def locate(text: str, problems: Iterable[Problem]) -> list[Problem]:
    """Add the line numbers to problems that only know their path."""
    root, _ = _load(strip_errors(text))
    return [
        problem if problem.line is not None else replace(problem, line=_line_of(root, problem.path))
        for problem in problems
    ]


def check_document(text: str, template: Template) -> tuple[Spec | None, list[Problem]]:
    """Gate 1: syntax, schema, and nothing changed that must not be (MUT-04)."""
    body = strip_errors(text)
    root, problems = _load(body)
    if root is None:
        return None, problems
    try:
        data = _plain(root)
    except _UnsupportedError as exc:
        return None, locate(body, [Problem(t("mutation.error.text"), exc.path)])
    problems = list(_header_problems(data, template))
    spec = None
    try:
        spec = type(template.spec).model_validate(data.get("spec", {}))
    except ValidationError as exc:
        problems += _spec_problems(exc)
    else:
        if template.action != CREATE:
            problems += _read_only_problems(spec, template.spec)
    return (None if problems else spec), locate(body, problems)


# --------------------------------------------------------------------------- error block


def strip_errors(text: str) -> str:
    """Remove the block that ``embed_errors`` wrote."""
    kept = []
    inside = False
    for line in text.splitlines(keepends=True):
        if inside and line.startswith("#"):
            inside = line.rstrip() != _ERRORS_END
            continue
        inside = line.startswith(_ERRORS_BEGIN)
        if not inside:
            kept.append(line)
    return "".join(kept)


def embed_errors(text: str, problems: Sequence[Problem]) -> str:
    """Put the problems on top of the document, for the next round of editing (MUT-05)."""
    shift = len(problems) + 2
    block = [
        f"{_ERRORS_BEGIN}{t('mutation.errors_block')} ====",
        *(f"# [{i}] {problem.text(shift)}" for i, problem in enumerate(problems, start=1)),
        _ERRORS_END,
    ]
    return "\n".join(block) + "\n" + strip_errors(text)
