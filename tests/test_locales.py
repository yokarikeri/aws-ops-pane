"""Message catalogs: complete, consistent and matching the code (I18N-05)."""

import ast
import json
import re
import string
import warnings
from pathlib import Path

import pytest

from aws_ops_pane import resources  # noqa: F401  (registers the adapters)
from aws_ops_pane.core import i18n
from aws_ops_pane.core.graph import LoadState
from aws_ops_pane.core.registry import registry
from aws_ops_pane.org.plan import Action, Mark

SRC = Path(__file__).parents[1] / "src" / "aws_ops_pane"
LOCALES = SRC / "locales"
PREFIXES = (
    "app|context|region|nav|view|col|rel|action|filter|table|detail|related|picker|dialog|help"
    "|copy|status|error|auth|value|weekday|doctor|mutation|spec|org|audit|change|history|cli"
)
KEY_PATTERN = re.compile(rf"^(?:{PREFIXES})\.[a-z0-9_.\-]+$")
# Literals that look like keys but are not (Textual action names, file and document names).
NOT_KEYS = frozenset({"app.focus_next", "change.yaml", "org.definition", "org.yaml"})
# Keys built at run time, so never found as literals.
DYNAMIC_PREFIXES = (
    "app.",
    "region.",
    "doctor.level.",
    "rel.",
    "weekday.",
    "status.",
    "view.",
    "nav.",
    "col.",
    "org.",
    "change.status.",
    "change.result.",
    "history.col.",
    "history.status.",
    "mutation.sg.",
    "mutation.instance.",
    "action.on.",
    "spec.elbv2.listener-rule.",
)


def catalog(lang: str) -> dict[str, str]:
    data = json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def placeholders(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def literal_keys() -> dict[str, Path]:
    """Every string literal in the source that looks like a message key."""
    found: dict[str, Path] = {}
    for path in sorted(SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            if node.value.endswith("."):  # the fixed part of a key built with an f-string
                continue
            if KEY_PATTERN.match(node.value) and node.value not in NOT_KEYS:
                found.setdefault(node.value, path)
    return found


def declared_keys() -> set[str]:
    """Keys that adapters declare (titles, columns, relations) or that are built at run time."""
    keys = {f"status.{state.value}" for state in LoadState}
    keys |= {f"weekday.{day}" for day in range(7)}
    keys |= {f"org.step.{action.value}" for action in Action}
    keys |= {f"org.mark.{mark.value}" for mark in Mark}
    for adapter in registry.all():
        keys |= {adapter.title, adapter.category}
        keys |= {column.label for column in adapter.columns}
        for relation in adapter.relations:
            keys |= {f"rel.{relation.name}", f"rel.{relation.reverse}"}
    return keys


ENGLISH = catalog("en")
LANGUAGES = i18n.available_languages()


def test_catalog_files_match_available_languages() -> None:
    assert sorted(LANGUAGES) == sorted(path.stem for path in LOCALES.glob("*.json"))


@pytest.mark.parametrize("lang", LANGUAGES)
def test_all_catalogs_have_the_same_keys(lang: str) -> None:  # I18N-05
    other = catalog(lang)
    assert sorted(set(ENGLISH) - set(other)) == [], f"missing in {lang}"
    assert sorted(set(other) - set(ENGLISH)) == [], f"only in {lang}"


@pytest.mark.parametrize("lang", LANGUAGES)
def test_placeholders_match_english(lang: str) -> None:  # I18N-05
    other = catalog(lang)
    mismatched = [
        k for k in ENGLISH if k in other and placeholders(other[k]) != placeholders(ENGLISH[k])
    ]
    assert mismatched == []


def test_keys_used_in_code_exist() -> None:  # I18N-05, I18N-01
    missing = {
        key: str(path.relative_to(SRC))
        for key, path in literal_keys().items()
        if key not in ENGLISH
    }
    assert missing == {}


def test_keys_declared_by_adapters_exist() -> None:  # I18N-05
    assert sorted(declared_keys() - set(ENGLISH)) == []


def test_keys_follow_the_naming_scheme() -> None:
    assert [key for key in ENGLISH if not KEY_PATTERN.match(key)] == []


def test_report_unused_keys() -> None:
    """Not a failure: keys can be referenced dynamically. Reported so they get noticed."""
    used = set(literal_keys()) | declared_keys()
    unused = sorted(
        key for key in ENGLISH if key not in used and not key.startswith(DYNAMIC_PREFIXES)
    )
    if unused:
        warnings.warn(f"catalog keys not referenced in code: {unused}", stacklevel=1)
