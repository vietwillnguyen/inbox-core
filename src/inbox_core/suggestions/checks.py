"""The checks a written suggestion passes in code, or the one rule it fails.

The model writes; this module decides. A failure keeps nothing, and the only thing it
reports is the name of the rule that stopped the suggestion, never any text.

The rules, in the order they run:

``length``
    Title, keywords and answer are within the limits below.
``language``
    The language the model reports is one the client's table lists.
``names``
    Personal names are taken out as the knowledge captions take them out
    (:func:`inbox_core.knowledge.captions.deidentify`), together with the visitor's and the
    agents' names from the conversation. A title or keyword that held one fails, since a
    question about one person is not a question the next visitor asks; in the answer the name
    is replaced by ``[name]``.
``secret``
    The knowledge gate (:mod:`inbox_core.knowledge.gate`): no password, code, key, email
    address or phone number the client's ``knowledge.allow`` does not list.
``amount``, ``date``, ``link``
    Every amount, date and link in the entry is also in the person's own words, so the
    model cannot add one. A date the entry writes that cannot be read fails ``date``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

import phonenumbers

from inbox_core.config import ClientConfig
from inbox_core.knowledge import KnowledgeEntry, fold
from inbox_core.knowledge.captions import NAME, deidentify, find_dates
from inbox_core.knowledge.gate import DEFAULT_RULES
from inbox_core.knowledge.gate import check as gate_check
from inbox_core.prices import price_mentions
from inbox_core.suggestions.types import SuggestionDraft

__all__ = [
    "MAX_ANSWER",
    "MAX_KEYWORD",
    "MAX_KEYWORDS",
    "MAX_TITLE",
    "MIN_ANSWER",
    "CheckedEntry",
    "Failed",
    "check_entry",
    "digests_of",
    "question_form",
]

MAX_TITLE = 160
MAX_KEYWORD = 80
MAX_KEYWORDS = 8
MIN_ANSWER = 12
MAX_ANSWER = 900
"""Limits in characters. An answer is a short reply a visitor reads, not a document."""


class Failed(Exception):  # noqa: N818 - control flow carrying a rule name
    """An entry failed a rule. ``rule`` is the whole message: a name, never text."""

    def __init__(self, rule: str) -> None:
        super().__init__(rule)
        self.rule = rule


@dataclass(frozen=True)
class CheckedEntry:
    """The entry after the checks: names taken out, and the day it stops being true, if it says."""

    title: str = field(repr=False)
    keywords: tuple[str, ...] = field(repr=False)
    answer: str = field(repr=False)
    expires_on: date | None


_LINK = re.compile(
    r"(?i)\b(?:https?://|www\.)[^\s<>\"']+"
    r"|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:/[^\s<>\"']*)?"
    r"(?![\w.])"
)
_EMAIL = re.compile(dict(DEFAULT_RULES)["email address"])
_CURRENCY = r"(?:\$|€|£|₫|đ|vnd|vnđ|usd|aud|eur|gbp|dong|dollars?|euros?|pounds?)"
_AMOUNT = re.compile(
    rf"(?i)(?<![\w.,])(?:{_CURRENCY}\s?)(?P<a>\d[\d.,]*)(?![\d])"
    rf"|(?<![\w.,])(?P<b>\d[\d.,]*)\s?(?P<u>k\b|{_CURRENCY}(?![a-z])|%|percent\b)"
    r"|(?<![\w.,])(?P<c>\d{1,3}(?:[.,]\d{3})+)(?![\d.,])"
)
_FIGURE_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_PLACEHOLDER = "zzprotected{n}x"


def _amount_value(text: str) -> str | None:
    cleaned = text.strip(".,")
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", cleaned):
        cleaned = re.sub(r"[.,]", "", cleaned)
    else:
        cleaned = cleaned.replace(",", ".")
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    return format(value.normalize(), "f")


def amounts_in(text: str) -> set[str]:
    """Every amount in ``text`` as a plain number: ``50.000đ``, ``50,000 VND`` and ``50k`` agree.

    A number is an amount when a currency mark or a percent sign is beside it, or when it is
    written with thousands separators. The currency marks include every one the published-price
    check knows (:func:`inbox_core.prices.price_mentions`), so ``A$12``, ``SGD 20`` and ``50p``
    count.
    """
    found: set[str] = set()
    for mention in price_mentions(text):
        figure = _FIGURE_NUMBER.search(mention)
        value = _amount_value(figure.group(0)) if figure else None
        if value is not None:
            found.add(value)
    for match in _AMOUNT.finditer(text):
        raw = match.group("a") or match.group("b") or match.group("c")
        value = _amount_value(raw or "")
        if value is None:
            continue
        unit = (match.group("u") or "").lower()
        if unit == "k":
            value = format((Decimal(value) * 1000).normalize(), "f")
        if unit in ("%", "percent"):
            value += "%"
        found.add(value)
    return found


def links_in(text: str) -> set[str]:
    """Every link in ``text`` without its scheme, ``www.``, trailing punctuation or slash."""
    found = set()
    for match in _LINK.finditer(text):
        link = match.group(0).rstrip(".,;:!?)]}'\"").lower()
        link = re.sub(r"^https?://", "", link)
        link = re.sub(r"^www\.", "", link).rstrip("/")
        if link:
            found.add(link)
    return found


def _protect(text: str, regions: Iterable[tuple[int, int]]) -> tuple[str, dict[str, str]]:
    """``text`` with each region swapped for a plain word, so name removal cannot touch it."""
    taken: list[tuple[int, int]] = []
    for start, end in sorted(regions):
        if not taken or start >= taken[-1][1]:
            taken.append((start, end))
    swapped: dict[str, str] = {}
    pieces: list[str] = []
    position = 0
    for n, (start, end) in enumerate(taken):
        key = _PLACEHOLDER.format(n=n)
        swapped[key] = text[start:end]
        pieces.append(text[position:start])
        pieces.append(key)
        position = end
    pieces.append(text[position:])
    return "".join(pieces), swapped


def _links_contacts_numbers(text: str, regions: Sequence[str]) -> list[tuple[int, int]]:
    spans = [m.span() for m in _LINK.finditer(text)]
    spans += [m.span() for m in _EMAIL.finditer(text)]
    for region in (*regions, None):
        spans += [
            (m.start, m.end)
            for m in phonenumbers.PhoneNumberMatcher(text, region, phonenumbers.Leniency.VALID)
        ]
    return spans


def _name_words(names: Iterable[str]) -> list[str]:
    words: set[str] = set()
    for name in names:
        whole = " ".join(name.split())
        if len(whole) >= 3:
            words.add(whole)
        words.update(part for part in re.split(r"[\s,]+", whole) if len(part) >= 3)
    return sorted(words, key=len, reverse=True)


def remove_names(
    text: str, names: Iterable[str], *, keep: Iterable[str], phone_regions: Sequence[str]
) -> str:
    """``text`` with personal names replaced by ``[name]``; links and contacts left as written.

    The caption name removal looks for names by their shape; the visitor's and the agents'
    names, known from the conversation, are removed wherever they appear, in any case.
    Links, emails and phone numbers are held aside, because that same removal also deletes
    them, and the rules after this one decide about them.
    """
    held, swapped = _protect(text, _links_contacts_numbers(text, phone_regions))
    for word in _name_words(names):
        held = re.sub(rf"(?i)(?<!\w){re.escape(word)}(?!\w)", NAME, held)
    held = deidentify(held, keep=keep, phone_regions=phone_regions)
    for key, original in swapped.items():
        held = held.replace(key, original)
    return held


def question_form(title: str) -> str:
    """A title as its folded words, sorted and without repeats, so a reordering is the same."""
    return " ".join(sorted(set(re.findall(r"\w+", fold(title)))))


def digests_of(cipher: object, title: str) -> tuple[str, ...]:
    """The keyed digests of a title's :func:`question_form`, the primary key's first."""
    digester = getattr(cipher, "keyed_digests", None)
    if digester is None:
        return ()
    result: tuple[str, ...] = digester(question_form(title), "inbox_suggestions.question")
    return result


def _facts_in_reply(entry_text: str, reply: str, today: date) -> None:
    for kind, found in (
        ("amount", amounts_in(entry_text)),
        ("link", links_in(entry_text)),
    ):
        said = amounts_in(reply) if kind == "amount" else links_in(reply)
        if not found <= said:
            raise Failed(kind)
    written = find_dates(entry_text, today, same_day=False)
    if written.dropped:
        raise Failed("date")
    if written.days and not set(written.days) <= set(find_dates(reply, today, same_day=False).days):
        raise Failed("date")


def check_entry(
    draft: SuggestionDraft,
    *,
    config: ClientConfig,
    replies: Sequence[str],
    names: Iterable[str],
    today: date,
    facts_in_reply: bool = True,
    require_language: bool = True,
) -> CheckedEntry:
    """The entry the checks accept, or :class:`Failed` naming the first rule it broke.

    ``replies`` are the person's own messages the amounts, dates and links must come from;
    ``facts_in_reply`` and ``require_language`` are False when an administrator edits an entry:
    they may add what they know, and the entry already has its language. Nothing here logs
    or keeps the text.
    """
    title = " ".join(draft.title.split())
    answer = draft.answer.strip()
    keywords = tuple(dict.fromkeys(" ".join(k.split()) for k in draft.keywords if k.strip()))
    if (
        not title
        or len(title) > MAX_TITLE
        or not keywords
        or len(keywords) > MAX_KEYWORDS
        or any(len(k) > MAX_KEYWORD for k in keywords)
        or not MIN_ANSWER <= len(answer) <= MAX_ANSWER
    ):
        raise Failed("length")
    if (require_language or draft.language) and draft.language not in config.triage.languages:
        raise Failed("language")

    keep = (config.organisation.name,)
    regions = config.knowledge.phone_regions
    named = tuple(names)
    cleaned_title = remove_names(title, named, keep=keep, phone_regions=regions)
    cleaned_keywords = tuple(
        remove_names(k, named, keep=keep, phone_regions=regions) for k in keywords
    )
    if NAME in cleaned_title or any(NAME in k for k in cleaned_keywords):
        raise Failed("names")
    written = answer
    answer = remove_names(answer, named, keep=keep, phone_regions=regions)
    if len(answer) < MIN_ANSWER:
        raise Failed("length")

    entry = KnowledgeEntry("suggestion", title, answer, keywords)
    if gate_check([entry], {"suggestion": "suggestion"}, config.knowledge):
        raise Failed("secret")

    expires: date | None = None
    if facts_in_reply:
        # The text as written: name removal also eats currency codes such as SGD.
        _facts_in_reply("\n".join((title, *keywords, written)), "\n".join(replies), today)
    days = find_dates(answer, today, same_day=False).days
    if days:
        expires = max(days)
    return CheckedEntry(title, keywords, answer, expires)
