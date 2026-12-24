"""Dependency direction between packages (DEV-06, AGENTS.md)."""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).parents[1] / "src" / "aws_ops_pane"
ROOT = "aws_ops_pane"

# package -> internal packages it may import (besides itself)
ALLOWED: dict[str, set[str]] = {
    "core": {"locales"},
    "config": {"core"},
    "aws": {"core", "config"},
    "resources": {"core", "aws"},
    "views": {"core"},
    "audit": {"core", "config"},
    "mutation": {"core", "config", "aws", "audit"},
    "org": {"core", "config", "aws"},
    "tui": {"core", "config", "aws", "resources", "views", "audit", "mutation"},
    "locales": set(),
}
# third-party library -> packages allowed to import it
RESTRICTED: dict[str, set[str]] = {
    "textual": {"tui"},
    "rich": {"tui"},
    "boto3": {"aws", "resources", "mutation"},
    "botocore": {"aws", "resources", "mutation"},
    "ruamel": {"audit", "mutation", "org"},
}


def _package_of(path: Path) -> str:
    relative = path.relative_to(SRC)
    return relative.parts[0] if len(relative.parts) > 1 else ""


def _imports(tree: ast.AST) -> list[str]:
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "use absolute imports"
            if node.module == ROOT:  # "from aws_ops_pane import resources"
                names.extend(f"{ROOT}.{alias.name}" for alias in node.names)
            elif node.module:
                names.append(node.module)
    return names


def find_violations(path: Path, source: str) -> list[str]:
    package = _package_of(path)
    if not package:  # top-level modules (cli.py, __main__.py) may import anything
        return []
    violations: list[str] = []
    for name in _imports(ast.parse(source)):
        parts = name.split(".")
        if parts[0] == ROOT and len(parts) > 1:
            target = parts[1]
            is_package = target in ALLOWED or (SRC / target).is_dir()
            if is_package and target != package and target not in ALLOWED.get(package, set()):
                violations.append(f"{package} must not import {ROOT}.{target}")
        elif parts[0] in RESTRICTED and package not in RESTRICTED[parts[0]]:
            violations.append(f"{package} must not import {parts[0]}")
    return violations


def test_every_package_has_a_rule() -> None:
    packages = {p.name for p in SRC.iterdir() if p.is_dir() and not p.name.startswith("_")}
    assert packages <= set(ALLOWED), f"add a rule for: {sorted(packages - set(ALLOWED))}"


def test_dependency_direction() -> None:  # DEV-06
    violations: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        for violation in find_violations(path, path.read_text(encoding="utf-8")):
            violations.append(f"{path.relative_to(SRC)}: {violation}")
    assert not violations, "\n".join(violations)


@pytest.mark.parametrize(
    ("module", "source", "expected"),
    [
        ("core/x.py", "import boto3", "core must not import boto3"),
        ("core/x.py", "from textual.app import App", "core must not import textual"),
        ("core/x.py", "from aws_ops_pane.aws.clients import ClientFactory", "core must not import"),
        ("aws/x.py", "from aws_ops_pane.tui.app import OpsPaneApp", "aws must not import"),
        ("resources/x.py", "from aws_ops_pane.mutation import gates", "resources must not import"),
        ("config/x.py", "import botocore.session", "config must not import botocore"),
        ("core/x.py", "from aws_ops_pane import resources", "core must not import"),
    ],
)
def test_checker_detects_forbidden_imports(
    module: str, source: str, expected: str
) -> None:  # DEV-06
    violations = find_violations(SRC / module, source)
    assert violations and expected in violations[0]


def test_checker_accepts_allowed_imports() -> None:
    assert (
        find_violations(SRC / "aws/x.py", "import boto3\nfrom aws_ops_pane.core import model") == []
    )
    assert find_violations(SRC / "tui/x.py", "from textual.app import App") == []
