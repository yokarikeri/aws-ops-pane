"""Rendering, parsing and gate 1 of the change document (MUT-01, MUT-04, MUT-05)."""

from typing import Annotated

import pytest
from pydantic import AfterValidator

from aws_ops_pane.core import i18n
from aws_ops_pane.core.mutator import Spec, SpecField
from aws_ops_pane.mutation.document import (
    Problem,
    Target,
    Template,
    check_document,
    embed_errors,
    render_template,
    strip_errors,
)

TARGET = Target("x-1", "012345678901", "ap-northeast-1", "sha256:00")


def _port(value: str) -> str:
    if value != "all" and not value.isdigit():
        raise ValueError("must be all or a port")
    return value


class Rule(Spec):
    ports: Annotated[str, AfterValidator(_port)]
    count: int = 1


class Thing(Spec):
    name: Annotated[str, SpecField("col.name", read_only=True)]
    rules: Annotated[tuple[Rule, ...], SpecField("col.ports")]
    tags: Annotated[dict[str, str], SpecField("col.tags")]


def template(tags: dict[str, str] | None = None, name: str = "web") -> Template:
    spec = Thing(name=name, rules=(Rule(ports="443"), Rule(ports="all")), tags=tags or {})
    return render_template("t.thing", "update", TARGET, spec, {"tags": ["aws:x = 1"]})


def messages(text: str, base: Template) -> list[str]:
    spec, problems = check_document(text, base)
    assert (spec is None) == bool(problems)
    return [problem.text() for problem in problems]


def test_template_text() -> None:  # MUT-01
    text = template({"Name": "web", "Port": "443"}).text
    header, _, body = text.partition("apiVersion")
    assert all(line.startswith("#") for line in header.splitlines())
    assert f"apiVersion{body}" == (
        "apiVersion: aws-ops-pane/v1\n"
        "kind: t.thing\n"
        "action: update  # [READ-ONLY]\n"
        "target:  # [READ-ONLY]\n"
        "  id: x-1\n"
        "  account_id: 012345678901\n"
        "  region: ap-northeast-1\n"
        "  fingerprint: sha256:00\n"
        "spec:\n"
        "  name: web  # [READ-ONLY] Name\n"
        "  # Ports\n"
        "  rules:\n"
        "    - ports: 443\n"
        "      count: 1\n"
        "    - ports: all\n"
        "      count: 1\n"
        "  # Tags\n"
        "  # aws:x = 1\n"
        "  tags:\n"
        "    Name: web\n"
        "    Port: 443\n"
    )


ODD = [
    *("443", "on", "null", "~", "", "012345678901", "1e3", "2026-01-01", "=", "<<", "-", "?", ":"),
    *(" lead", "trail ", "a: b", "a #b", "#x", "- x", "日本語🎉", "l1\nl2\n", "tab\tx", "'q'"),
    *('"dq"', "\\n", "*a", "&a", "!x", "%x", "@x", "`x", "{a", "[b", "a,b", "a:", "\r", "x\x85y"),
    *("\u2028", "\ufeff", "\u00a0", "\x07", "x" * 200 + " " + "y" * 200, "---", "...", "|", ">"),
]


@pytest.mark.parametrize("lang", ["en", "ja"])
def test_round_trip_keeps_every_text(lang: str) -> None:  # MUT-01
    """YAML must not turn tag keys or values into numbers, booleans or nothing."""
    i18n.set_language(lang)
    tags = {f"k{i}": value for i, value in enumerate(ODD)} | {v: "1" for v in ODD if v}
    base = template(tags, name="012")
    spec, problems = check_document(base.text, base)
    assert not problems
    assert spec == base.spec


def test_empty_containers_are_easy_to_fill_and_to_clear() -> None:
    base = template()
    assert base.text.endswith("  tags:\n")
    spec, problems = check_document(base.text + "    a: b\n", base)
    assert not problems and isinstance(spec, Thing) and spec.tags == {"a": "b"}
    assert messages(base.text.replace("  tags:\n", ""), base) == ["line 13: spec.tags: is required"]


def test_schema_errors_have_a_line_and_a_path() -> None:  # MUT-04
    base = template({"a": "b"})
    lines = base.text.splitlines()
    text = (
        base.text.replace("ports: 443", "ports: http")
        .replace("count: 1", "count: many", 1)
        .replace("    a: b", "    a:\n      - b\n  extra: 1")
    )
    ports = lines.index("    - ports: 443") + 1
    found = messages(text, base)
    assert found[0] == f"line {ports}: spec.rules[0].ports: must be all or a port"
    assert found[1].startswith(f"line {ports + 1}: spec.rules[0].count: ")
    assert found[2].endswith("spec.tags.a: must be a plain text value")
    assert found[3].endswith("spec.extra: unknown field")


def test_syntax_errors_have_a_line() -> None:  # MUT-04
    base = template({"a": "b"})
    count = len(base.text.splitlines())
    (found,) = messages(base.text + "    a: c\n", base)
    assert found.startswith(f"line {count + 1}: invalid YAML: ") and "duplicate" in found
    assert "invalid YAML" in messages(base.text + "\tx: 1\n", base)[0]
    assert messages("", base) == ["must be a mapping (key: value)"]
    assert "invalid YAML" in messages(base.text + "---\na: 1\n", base)[0]


@pytest.mark.parametrize("value", ["!!binary aGk=", "!!python/object:os.system x", "&x [*x]"])
def test_exotic_yaml_is_rejected(value: str) -> None:
    base = template({"a": "b"})
    assert messages(base.text.replace("a: b", f"a: {value}"), base)


@pytest.mark.parametrize(
    ("old", "new", "path"),
    [
        ("kind: t.thing", "kind: t.other", "kind"),
        ("action: update", "action: delete", "action"),
        ("  id: x-1", "  id: x-2", "target.id"),
        ("  region: ap", "  regions: ap", "target.region"),
        ("sha256:00", "sha256:01", "target.fingerprint"),
        ("name: web", "name: other", "spec.name"),
        ("apiVersion: aws-ops-pane/v1", "apiVersion: v2", "apiVersion"),
    ],
)
def test_read_only_parts(old: str, new: str, path: str) -> None:  # MUT-04
    base = template()
    found = messages(base.text.replace(old, new), base)
    assert any(line.endswith(f"{path}: [READ-ONLY] must not be changed") for line in found)


def test_error_block_round_trip() -> None:  # MUT-05
    base = template()
    text = base.text.replace("ports: 443", "ports: http") + "# my note\n"
    _, problems = check_document(text, base)
    marked = embed_errors(text, problems)
    # The number points at the line in the file that the user sees.
    number = int(marked.splitlines()[1].split("line ")[1].split(":")[0])
    assert marked.splitlines()[number - 1] == "    - ports: http"
    assert strip_errors(marked) == text
    assert check_document(marked, base)[1] == problems
    again = embed_errors(marked, [Problem("two\nlines")])
    assert again.count("==== aws-ops-pane") == 2 and "# [1] two lines\n" in again


def test_damaged_error_block_does_not_eat_the_document() -> None:
    base = template()
    lines = embed_errors(base.text, [Problem("x")]).splitlines(keepends=True)
    del lines[2]
    assert "apiVersion" in strip_errors("".join(lines))
