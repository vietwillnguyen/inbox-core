"""The secret gate: a sync that would publish anything that looks private publishes nothing.

Every entry, hand-written ones included, is checked before the knowledge file
is written. The gate fails closed: one finding anywhere stops the whole sync,
because a reviewer skimming a long diff should never be the only thing between
a door code and the public.

It looks for:

- passwords and lock, door, gate or PIN codes written next to their value;
- access keys and tokens in well-known formats, and private key blocks;
- email addresses;
- phone numbers, found with ``phonenumbers`` in the formats of the client's
  ``knowledge.phone_regions`` and in international format from anywhere;
- the client's own ``knowledge.deny`` regular expressions;
- the same things in an entry's ``Reply:`` lines, and a reply that states a number,
  link or email address its entry does not.

Values listed in ``knowledge.allow`` (an organisation's published address or
phone number) are let through. A finding names the source, the entry and the
rule that matched, never the matched value or the entry's title.

:func:`unlisted_contacts` applies the same email and phone rules, and the same
``allow`` list, to a generated reply, because a knowledge file written or
edited by hand never passes through the gate.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

import phonenumbers

from inbox_core.config import KnowledgePolicy
from inbox_core.knowledge import KnowledgeEntry, fold
from inbox_core.knowledge.replies import reply_problems

__all__ = [
    "DEFAULT_RULES",
    "Finding",
    "GateError",
    "check",
    "listed_phone_spans",
    "unlisted_contacts",
]

DEFAULT_RULES: tuple[tuple[str, str], ...] = (
    (
        "password",
        r"(?i)\b(?:password|passcode|passwd|pass\s*word|mat\s*khau|contrasena)s?\b"
        r"[^\n]{0,20}?(?::|=|\bis\b|\bla\b)\s*\S",
    ),
    (
        "lock or access code",
        r"(?i)\b(?:combination|combo|padlock|lock|pin|ma\s*khoa|"
        r"(?:door|gate|access|lock|entry|alarm|wifi|wi-fi)\s+code|code\s*(?::|=|\bis\b))"
        r"[^\n\d]{0,25}\d(?:[\s.-]?\d){2,}",
    ),
    (
        "access key or token",
        r"\bAKIA[0-9A-Z]{16}\b|\bAIza[0-9A-Za-z_-]{35}\b|\bgh[pousr]_[A-Za-z0-9]{36,}\b"
        r"|\bxox[abposr]-[A-Za-z0-9-]{10,}|\bsk-[A-Za-z0-9_-]{20,}"
        r"|(?i:\b(?:api[_ -]?key|secret|token)\b\s*[:=]\s*\S{8,})",
    ),
    ("private key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("email address", r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
)
"""The built-in rules, by name. A client adds its own with ``knowledge.deny``."""


class GateError(ValueError):
    """The gate cannot run as configured, such as an unknown phone region."""


@dataclass(frozen=True)
class Finding:
    """One entry that tripped one rule.

    Never carries the matched text, nor the entry's title, which may hold it.
    """

    source_id: str
    entry_id: str
    rule: str

    def describe(self) -> str:
        """One line for a log or report: source, entry and rule, no value."""
        return f"source {self.source_id!r}, entry {self.entry_id}: {self.rule}"


def _allowed(policy: KnowledgePolicy) -> tuple[frozenset[str], frozenset[str]]:
    texts = frozenset(" ".join(value.split()).casefold() for value in policy.allow)
    phones: set[str] = set()
    for value in policy.allow:
        for region in (*policy.phone_regions, None):
            try:
                number = phonenumbers.parse(value, region)
            except phonenumbers.NumberParseException:
                continue
            if phonenumbers.is_valid_number(number):
                phones.add(phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164))
    return texts, frozenset(phones)


_EMAIL = re.compile(dict(DEFAULT_RULES)["email address"])


def _rules(policy: KnowledgePolicy) -> list[tuple[str, re.Pattern[str]]]:
    custom = [(f"deny pattern {i}", p) for i, p in enumerate(policy.deny, start=1)]
    return [(name, re.compile(pattern)) for name, pattern in (*DEFAULT_RULES, *custom)]


def _phone_hits(text: str, regions: Sequence[str], allowed: frozenset[str]) -> bool:
    # Any region's matcher finds a number written in international format;
    # with no region configured, only those are looked for.
    for region in tuple(regions) or (None,):
        for match in phonenumbers.PhoneNumberMatcher(text, region, phonenumbers.Leniency.VALID):
            e164 = phonenumbers.format_number(match.number, phonenumbers.PhoneNumberFormat.E164)
            if e164 not in allowed:
                return True
    return False


def _entry_rules(
    entry: KnowledgeEntry,
    rules: Iterable[tuple[str, re.Pattern[str]]],
    policy: KnowledgePolicy,
    allowed: tuple[frozenset[str], frozenset[str]],
) -> list[str]:
    allowed_texts, allowed_phones = allowed
    raw = "\n".join(
        (entry.title, *entry.keywords, entry.text, *(text for _, text in entry.replies))
    )
    tripped = []
    for name, rule in rules:
        for candidate in (raw, fold(raw)):
            hits = (" ".join(m.group(0).split()).casefold() for m in rule.finditer(candidate))
            if any(hit not in allowed_texts for hit in hits):
                tripped.append(name)
                break
    if _phone_hits(raw, policy.phone_regions, allowed_phones):
        tripped.append("phone number")
    if any(reply_problems(entry, code) for code, _ in entry.replies):
        tripped.append("reply states a fact the entry does not")
    return tripped


def check(
    entries: Sequence[KnowledgeEntry], origin: Mapping[str, str], policy: KnowledgePolicy
) -> list[Finding]:
    """Every rule every entry trips; empty when the knowledge may be published.

    ``origin`` maps an entry id to its source id, for the report. Raises
    :class:`GateError` for a phone region ``phonenumbers`` does not know.
    """
    unknown = sorted(set(policy.phone_regions) - phonenumbers.SUPPORTED_REGIONS)
    if unknown:
        raise GateError(f"knowledge.phone_regions has unknown region(s): {', '.join(unknown)}")
    rules = _rules(policy)
    allowed = _allowed(policy)
    return [
        Finding(origin.get(entry.id, "?"), entry.id, rule)
        for entry in entries
        for rule in _entry_rules(entry, rules, policy, allowed)
    ]


def unlisted_contacts(text: str, policy: KnowledgePolicy) -> list[str]:
    """The kinds of contact detail in ``text`` that ``knowledge.allow`` does not list.

    Each is ``"email address"`` or ``"phone number"``; empty when every one is
    listed, or there is none. Never carries the matched value.
    """
    allowed_texts, allowed_phones = _allowed(policy)
    kinds = []
    if any(m.group(0).casefold() not in allowed_texts for m in _EMAIL.finditer(text)):
        kinds.append("email address")
    if _phone_hits(text, policy.phone_regions, allowed_phones):
        kinds.append("phone number")
    return kinds


def listed_phone_spans(text: str, policy: KnowledgePolicy) -> list[tuple[int, int]]:
    """Where ``text`` gives a phone number that ``knowledge.allow`` lists, as spans.

    The pipeline's payment-details check (:mod:`inbox_core.payments`) skips a
    number inside one: a published phone number is not an account number.
    """
    _, allowed_phones = _allowed(policy)
    if not allowed_phones:
        return []
    spans: set[tuple[int, int]] = set()
    for region in tuple(policy.phone_regions) or (None,):
        for match in phonenumbers.PhoneNumberMatcher(text, region, phonenumbers.Leniency.VALID):
            e164 = phonenumbers.format_number(match.number, phonenumbers.PhoneNumberFormat.E164)
            if e164 in allowed_phones:
                spans.add((match.start, match.end))
    return sorted(spans)
