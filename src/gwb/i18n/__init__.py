"""Internationalization: ``t(key, lang)`` lookups over the message catalog."""

from __future__ import annotations

from gwb.i18n.messages import MESSAGES

__all__ = ["MESSAGES", "t"]


def t(key: str, lang: str = "en", **kw) -> str:
    """Return the message for *key* in *lang*, formatted with *kw*.

    - Missing key: the key itself is returned.
    - Missing placeholder arguments: the unformatted template is returned.
    - Unknown language falls back to English.
    """
    table = MESSAGES.get(lang, MESSAGES["en"])
    text = table.get(key)
    if text is None:
        return key
    try:
        return text.format(**kw)
    except (KeyError, IndexError):
        return text
