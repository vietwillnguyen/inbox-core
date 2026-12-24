"""The check that keeps a knowledge entry's quick reply true to the entry.

A quick reply tap sends the entry's own short reply as it is, with no model, so the reply
gets the checks any other public text gets (:func:`reply_problems`): every number (a time, an
amount, a door code), link and email in it appears, as a whole token, in the entry's title,
text or public link; and, with the client's knowledge policy, the payment-details and price
checks and the contact allow-list hold. The knowledge gate runs it on every entry and the
pipeline runs it each time a reply is sent. A reply that fails is never sent as fixed text:
the tap is answered by the model from that one entry instead, under the checks of any model
answer. Problems name the kind of fact and the language, never the text.
"""

from __future__ import annotations

import re

from inbox_core.config import KnowledgePolicy
from inbox_core.knowledge import KnowledgeEntry, fold
from inbox_core.payments import check_payment_details
from inbox_core.prices import check_prices

__all__ = ["reply_problems", "stated_facts"]

_NUMBER = re.compile(r"\d+(?:[.,:]\d+)*")
_LINK = re.compile(r"https?://[^\s<>\"')\]]+", re.IGNORECASE)
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_TRAILING = ".,;:!?"
_NAMES = {"number": "a number", "link": "a link", "email": "an email address"}


def stated_facts(text: str) -> dict[str, tuple[str, ...]]:
    """The numbers, links and emails ``text`` states, by kind, folded, trailing stops dropped."""
    links = tuple(fold(m.group(0).rstrip(_TRAILING)) for m in _LINK.finditer(text))
    rest = _LINK.sub(" ", text)
    return {
        "number": tuple(m.group(0).rstrip(_TRAILING) for m in _NUMBER.finditer(rest)),
        "link": links,
        "email": tuple(fold(m.group(0)) for m in _EMAIL.finditer(rest)),
    }


def reply_problems(
    entry: KnowledgeEntry, language: str, policy: KnowledgePolicy | None = None
) -> tuple[str, ...]:
    """What is wrong with the entry's reply in ``language``; empty when there is none or it is fine.

    Each number, link and email the reply states must appear whole in the entry's title, text or
    public link, ignoring case and accents. With ``policy`` the reply also passes the
    payment-details and price checks against the entry and may give only contact details the
    policy lists.
    """
    reply = entry.reply(language)
    if reply is None:
        return ()
    from inbox_core.knowledge.gate import listed_phone_spans, unlisted_contacts

    held = stated_facts("\n".join((entry.title, entry.text, entry.url or "")))
    name = f"the {language!r} reply of entry {entry.id}"
    problems = [
        f"{name} states {_NAMES[kind]} that the entry does not"
        for kind, found in stated_facts(reply).items()
        if any(fact not in held[kind] for fact in found)
    ]
    if policy is not None:
        passages = [f"{entry.title}\n{entry.text}"]
        payments = check_payment_details(reply, passages, exempt=listed_phone_spans(reply, policy))
        if payments.unstated:
            problems.append(f"{name} gives payment details that the entry does not")
        if check_prices(reply, passages, price_question=False).unstated:
            problems.append(f"{name} states a price that the entry does not")
        problems.extend(
            f"{name} has an unlisted {kind}" for kind in unlisted_contacts(reply, policy)
        )
    return tuple(problems)
