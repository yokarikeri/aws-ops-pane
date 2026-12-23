"""Message catalog lookup (docs/specs/06-i18n-timezone.md)."""

import json
from functools import cache
from importlib.resources import files

FALLBACK_LANGUAGE = "en"
_LOCALES_PACKAGE = "aws_ops_pane.locales"


class _State:
    language: str = FALLBACK_LANGUAGE


@cache
def _catalog(lang: str) -> dict[str, str]:
    text = files(_LOCALES_PACKAGE).joinpath(f"{lang}.json").read_text(encoding="utf-8")
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError(f"locale catalog {lang}.json must be a JSON object")
    return {str(key): str(value) for key, value in data.items()}


@cache
def available_languages() -> tuple[str, ...]:
    """Languages that have a catalog, fallback language first."""
    names = sorted(
        entry.name.removesuffix(".json")
        for entry in files(_LOCALES_PACKAGE).iterdir()
        if entry.name.endswith(".json")
    )
    names.sort(key=lambda name: name != FALLBACK_LANGUAGE)
    return tuple(names)


def set_language(lang: str) -> None:
    if lang not in available_languages():
        raise ValueError(
            f"unknown language: {lang!r} (available: {', '.join(available_languages())})"
        )
    _State.language = lang


def get_language() -> str:
    return _State.language


def lookup(key: str, lang: str) -> str | None:
    """Return the raw catalog text for ``key`` in ``lang`` (no fallback, no formatting)."""
    return _catalog(lang).get(key)


def english(key: str) -> str:
    """The English text, for finding things by it whatever the display language."""
    return lookup(key, FALLBACK_LANGUAGE) or key


def t(key: str, /, **params: object) -> str:
    """Translate ``key``. Falls back to English, then to the key itself; never raises."""
    text = lookup(key, _State.language)
    if text is None and _State.language != FALLBACK_LANGUAGE:
        text = lookup(key, FALLBACK_LANGUAGE)
    if text is None:
        return key
    if not params:
        return text
    try:
        return text.format(**params)
    except KeyError, IndexError, ValueError:
        return text
