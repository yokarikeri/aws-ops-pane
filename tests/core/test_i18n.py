import pytest

from aws_ops_pane.core import i18n
from aws_ops_pane.core.i18n import t


def test_translate_with_parameters() -> None:  # I18N-01
    assert t("status.denied", action="ec2:DescribeVpcs") == "Access denied: ec2:DescribeVpcs"


def test_unknown_key_returns_the_key() -> None:  # I18N-04
    assert t("no.such.key", anything=1) == "no.such.key"


def test_missing_parameter_does_not_raise() -> None:  # I18N-04
    assert t("status.denied") == "Access denied: {action}"


def test_english_is_available_and_first() -> None:  # I18N-02
    assert i18n.available_languages()[0] == "en"


def test_unknown_language_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown language"):
        i18n.set_language("xx")
    assert i18n.get_language() == "en"
