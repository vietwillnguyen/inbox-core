"""The check that keeps a knowledge entry's quick reply true to the entry.

A quick reply tap sends the entry's own short reply as it is, with no model, so the reply
must not state a fact the entry does not. Code checks that every time, amount, link and email
in a reply appears in the entry's title, text or public link (:func:`reply_problems`), as
:mod:`inbox_core.knowledge.gate` checks a generated reply's contacts. A reply that fails is
never sent as fixed text: the tap is answered by the model from that one entry instead.
Problems name the kind of fact and the language, never the text.
"""

from __future__ import annotations

import re

from inbox_core.knowledge import KnowledgeEntry, fold

__all__ = ["reply_problems", "stated_facts"]

_TIME = re.compile(
    r"\b\d{1,2}[:h]\d{2}(?:\s?[ap]m)?\b|\b\d{1,2}\s?[ap]m\b|\b\d{1,2}h\b", re.IGNORECASE
)
_MONEY = re.compile(
    r"[$€£₫]\s?\d[\d.,]*|\b\d[\d.,]*\s?(?:[$€£₫đ]|usd|vnd|eur|gbp|dollars?|dong)(?!\w)"
    r"|\b\d[\d.,]*\s?(?:k|nghin|ngan|trieu)\b",
    re.IGNORECASE,
)
_LINK = re.compile(r"https?://[^\s<>\"')\]]+", re.IGNORECASE)
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_TRAILING = ".,;:!?"


def _squash(text: str) -> str:
    return "".join(fold(text).split())


def stated_facts(text: str) -> dict[str, tuple[str, ...]]:
    """The times, amounts, links and emails ``text`` states, by kind, as written."""
    links = tuple(m.group(0).rstrip(_TRAILING) for m in _LINK.finditer(text))
    without_links = _LINK.sub(" ", text)
    return {
        "time": tuple(m.group(0) for m in _TIME.finditer(without_links)),
        "amount": tuple(
            m.group(0).strip().rstrip(_TRAILING) for m in _MONEY.finditer(without_links)
        ),
        "link": links,
        "email": tuple(m.group(0) for m in _EMAIL.finditer(without_links)),
    }


def reply_problems(entry: KnowledgeEntry, language: str) -> tuple[str, ...]:
    """What is wrong with the entry's reply in ``language``; empty when there is none or it is fine.

    Each time, amount, link and email the reply states must appear in the entry's title, text or
    public link, ignoring case, accents and spacing.
    """
    reply = entry.reply(language)
    if reply is None:
        return ()
    held = _squash("\n".join((entry.title, entry.text, entry.url or "")))
    problems = []
    for kind, found in stated_facts(reply).items():
        if any(_squash(fact) not in held for fact in found):
            problems.append(
                f"the {language!r} reply of entry {entry.id} states a {kind} "
                "that the entry's text does not"
            )
    return tuple(problems)
