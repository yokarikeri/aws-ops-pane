from pathlib import Path

import pytest

from aws_ops_pane.core.errors import ConfigError
from aws_ops_pane.org.definition import load_definition, parse_definition, render_template
from tests.org.helpers import MANAGEMENT_ID, definition, template


def test_template_is_valid_and_uses_the_given_values() -> None:  # ORG-13
    parsed = definition()
    assert parsed.management_account_id == MANAGEMENT_ID
    assert [a.email for a in parsed.accounts] == [
        "ops+aop-log-archive@example.com",
        "ops+aop-audit@example.com",
        "ops+aop-verify@example.com",
    ]
    assert "@@" not in template()
    # "Null" is a condition operator here, not the YAML null.
    assert parsed.service_control_policies[0].statements[1]["Condition"]["Null"]


def test_template_rejects_a_bad_address() -> None:  # ORG-13
    with pytest.raises(ConfigError):
        render_template(MANAGEMENT_ID, "not-an-address")
    with pytest.raises(ConfigError, match="management_account_id"):
        render_template("12", "ops@example.com")


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("home_region:", "home_regoin:", "home_regoin"),
        ("    ou: Sandbox", "    ou: Nowhere", "unknown OU 'Nowhere'"),
        ("  - path: Sandbox\n", "  - path: Security\n", "duplicate 'Security'"),
        ("+aop-audit@", "+aop-verify@", "accounts.email: duplicate"),
        ("targets: [Suspended]", "targets: [Gone]", "unknown target 'Gone'"),
        ("accounts: [aop-verify]", "accounts: [nobody]", "unknown account 'nobody'"),
        ("    - group: aop-verifiers\n      permission_set: aop-admin",
         "    - group: other\n      permission_set: aop-admin", "unknown group 'other'"),
        ("[ap-northeast-1, ap-northeast-3, us-east-1]", "[us-east-1]", "include home_region"),
        ("log_archive_account: Log Archive", "log_archive_account: Audit", "must differ"),
        ("  - path: Security\n", "  - path: Security\n    governed: true\n", "remove governed"),
        ("  - path: Workloads\n    governed: true\n", "  - path: Workloads\n",
         "governed but its parent is not"),
        ('version: "4.0"', 'version: "3.3"', "landing_zone.version"),
        ("apiVersion: aws-ops-pane/v1", "apiVersion: other/v1", "apiVersion"),
    ],
)  # fmt: skip
def test_mistakes_are_reported(old: str, new: str, message: str) -> None:  # ORG-01
    assert old in template()
    with pytest.raises(ConfigError) as info:
        parse_definition(template().replace(old, new, 1))
    assert message in str(info.value)


def test_service_accounts_must_share_a_top_level_ou() -> None:  # ORG-01
    text = template().replace("+aop-audit@example.com\n    ou: Security",
                              "+aop-audit@example.com\n    ou: Sandbox")  # fmt: skip
    with pytest.raises(ConfigError, match="same OU directly under Root"):
        parse_definition(text)


@pytest.mark.parametrize("text", ["- a\n", "a: [", ""])
def test_not_a_definition(text: str) -> None:  # ORG-01
    with pytest.raises(ConfigError, match=r"org\.yaml"):
        parse_definition(text)


def test_missing_file(tmp_path: Path) -> None:  # ORG-01
    with pytest.raises(ConfigError, match=r"none\.yaml"):
        load_definition(tmp_path / "none.yaml")
