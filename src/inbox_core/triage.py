"""The triage contract: typed signals in, a tier out, decided in code.

A classifier is asked only what a classifier can be trusted with: what the
message is about, what language it is in, whether the writer asked for a
person, and whether money or a commitment is mentioned (and, for a client that
answers prices, whether that mention is only a question about a usual price; for
a client that names published money topics, whether it is only a general
question about one of them).
It is never asked what to do. :func:`derive_tier` decides that, from the client's category table,
because the consequence of a wrong tier on a sensitive message is not a quality
problem.

The four rules, in this order, and the order is the design:

1. An executive category, or any mention of money or a commitment, is
   ``needs_executive``. First, so nothing below can talk it down. The one
   exception is a client's own choice: with ``triage.prices`` set to anything
   but ``always_hand_off``, a message whose only money is a question about a
   usual price (:func:`is_price_question`) is not escalated by this rule; it
   is triaged by the rules below like any other, and the pipeline checks the
   reply's prices in code before anything is delivered. The same holds for a
   client that names ``triage.published_money_topics``: a message whose only
   money is a general question about one of them
   (:func:`is_published_money_question`) is triaged like any other, and the
   pipeline checks every amount and payment detail in the reply against the
   passages it cites.
2. Otherwise a skipped category (``automated``) is ``skip``, whatever the
   confidence and even if the text "asks for a person": an auto-responder
   saying "contact my colleague" must not start a loop.
3. Otherwise an unsupported language, a language the client hands to a person
   (``triage.person_languages``), an explicit ask for a person, a message
   that says the assistant's earlier answer did not help or repeats a
   question it already answered, or a confidence below the threshold (or not
   a finite number) is ``needs_admin``. This is the fail-closed rule, and the
   hand-off after one answer that did not land (the last two signals are
   asked only when the conversation so far holds an answer of the
   assistant's).
4. Otherwise ``auto_answer`` if the category may be auto-answered, and
   ``needs_admin`` for everything else, including a category the table does
   not list.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Literal, Protocol, runtime_checkable

from inbox_core.config import TriagePolicy
from inbox_core.messages import IncomingMessage

__all__ = [
    "ESCALATING_TIERS",
    "TIERS",
    "RetryingClassifier",
    "Tier",
    "TriageClassifier",
    "TriageDecision",
    "TriageSignals",
    "TriageUnavailable",
    "decide",
    "deciding_row",
    "derive_tier",
    "escalation_reason",
    "is_confident",
    "is_price_question",
    "is_published_money_question",
    "missed_answer",
    "signals_from_payload",
]

Tier = Literal["auto_answer", "needs_admin", "needs_executive", "skip"]
"""Who handles a message: the assistant, a person, a senior person, or nobody."""

TIERS: tuple[Tier, ...] = ("auto_answer", "needs_admin", "needs_executive", "skip")

ESCALATING_TIERS: frozenset[Tier] = frozenset({"needs_admin", "needs_executive"})
"""Tiers that hand a message to a person."""

_SAFE_CODE = re.compile(r"^[a-z]{2,3}(-[a-z0-9]{2,8})?$")


class TriageUnavailable(RuntimeError):  # noqa: N818 - the established name clients catch
    """The classifier could not produce a usable answer.

    Raised rather than guessed, for a transport failure and for a malformed
    response alike. The pipeline retries a bounded number of times and then
    treats the message as ``needs_admin``: an unavailable classifier must never
    silently become "probably an FAQ". The message carries ids and, for a
    provider failure, the provider's redacted reason: never message text or
    API keys.
    """


@dataclass(frozen=True)
class TriageSignals:
    """What a classifier reports. No tier, deliberately.

    ``asks_listed_price`` is asked only of a client whose ``triage.prices``
    answers prices: every mention of money in the message is a question about
    what something usually costs, with no refund, discount, dispute,
    negotiation or custom quote. It is false for everyone else.

    ``asks_published_money`` is asked only of a client that names
    ``triage.published_money_topics``: every mention of money in the message
    is only a general question about one of them. It is false for everyone
    else.

    ``says_unhelpful`` and ``repeats_question`` are asked only when the
    conversation so far holds an answer of the assistant's
    (:func:`inbox_core.history.has_earlier_answer`): the message says that
    answer did not help, and the message asks again, in other words, what that
    answer was given for. Each is false whenever it was not asked.
    """

    category: str
    language: str
    confidence: float
    asks_for_human: bool
    mentions_money_or_commitment: bool
    classifier: str
    asks_listed_price: bool = False
    asks_published_money: bool = False
    says_unhelpful: bool = False
    repeats_question: bool = False

    def as_record(self) -> dict[str, object]:
        """A JSON-ready form holding categories, codes and numbers only."""
        record: dict[str, object] = {
            "category": self.category,
            "language": self.language,
            "confidence": round(float(self.confidence), 4),
            "asks_for_human": bool(self.asks_for_human),
            "mentions_money_or_commitment": bool(self.mentions_money_or_commitment),
            "classifier": self.classifier,
        }
        if self.asks_listed_price:
            record["asks_listed_price"] = True
        if self.asks_published_money:
            record["asks_published_money"] = True
        if self.says_unhelpful:
            record["says_unhelpful"] = True
        if self.repeats_question:
            record["repeats_question"] = True
        return record


@dataclass(frozen=True)
class TriageDecision(TriageSignals):
    """Signals plus the tier the policy derived from them."""

    tier: Tier = "needs_admin"

    def signals(self) -> TriageSignals:
        """The classifier's signals without the tier."""
        return TriageSignals(
            category=self.category,
            language=self.language,
            confidence=self.confidence,
            asks_for_human=self.asks_for_human,
            mentions_money_or_commitment=self.mentions_money_or_commitment,
            classifier=self.classifier,
            asks_listed_price=self.asks_listed_price,
            asks_published_money=self.asks_published_money,
            says_unhelpful=self.says_unhelpful,
            repeats_question=self.repeats_question,
        )

    def with_tier(self, tier: Tier) -> TriageDecision:
        """A copy with another tier, for an escalation decided after triage."""
        return replace(self, tier=tier)


@runtime_checkable
class TriageClassifier(Protocol):
    """One call, four answers. Raises :class:`TriageUnavailable` rather than guessing."""

    @property
    def name(self) -> str:
        """A short identifier for audit records and logs."""
        ...

    def classify(self, message: IncomingMessage) -> TriageSignals:
        """The signals for ``message``."""
        ...


def is_confident(confidence: float, policy: TriagePolicy) -> bool:
    """Whether ``confidence`` clears the policy's threshold. Never true for NaN."""
    threshold = policy.confidence_threshold
    return threshold is not None and math.isfinite(confidence) and confidence >= threshold


def is_price_question(signals: TriageSignals, policy: TriagePolicy) -> bool:
    """Whether the money this message mentions is only a usual-price question the client answers.

    Never true under ``triage.prices = "always_hand_off"``, so for such a
    client every mention of money stays ``needs_executive``.
    """
    return (
        policy.answers_prices
        and bool(signals.mentions_money_or_commitment)
        and signals.asks_listed_price is True
    )


def is_published_money_question(signals: TriageSignals, policy: TriagePolicy) -> bool:
    """Whether the money this message mentions is only a question about a published money topic.

    Never true for a client that names no ``triage.published_money_topics``,
    so for such a client nothing changes.
    """
    return (
        policy.answers_published_money
        and bool(signals.mentions_money_or_commitment)
        and signals.asks_published_money is True
    )


def missed_answer(signals: TriageSignals) -> bool:
    """Whether the sender says the assistant's earlier answer did not land.

    Either they say it did not help, or they ask the same thing again. Only
    ever true for a message classified with the conversation so far.
    """
    return bool(signals.says_unhelpful or signals.repeats_question)


def _escalating_money(signals: TriageSignals, policy: TriagePolicy) -> bool:
    """A mention of money the client has not chosen to let through."""
    return bool(signals.mentions_money_or_commitment) and not (
        is_price_question(signals, policy) or is_published_money_question(signals, policy)
    )


def derive_tier(signals: TriageSignals, policy: TriagePolicy) -> Tier:
    """Which tier handles this message. Pure, deterministic, never chosen by a model."""
    rule = policy.category(signals.category)
    money = _escalating_money(signals, policy)
    if (rule is not None and rule.escalates_to == "needs_executive") or money:
        return "needs_executive"

    if rule is not None and rule.escalates_to == "skip":
        return "skip"

    if (
        not policy.answers_language(signals.language)
        or signals.asks_for_human
        or missed_answer(signals)
        or not is_confident(signals.confidence, policy)
    ):
        return "needs_admin"

    if rule is not None and rule.auto_answer:
        return "auto_answer"
    return "needs_admin"


def decide(signals: TriageSignals, policy: TriagePolicy) -> TriageDecision:
    """``signals`` plus its derived tier, as one immutable record."""
    return TriageDecision(
        category=signals.category,
        language=signals.language,
        confidence=signals.confidence,
        asks_for_human=signals.asks_for_human,
        mentions_money_or_commitment=signals.mentions_money_or_commitment,
        classifier=signals.classifier,
        asks_listed_price=signals.asks_listed_price,
        asks_published_money=signals.asks_published_money,
        says_unhelpful=signals.says_unhelpful,
        repeats_question=signals.repeats_question,
        tier=derive_tier(signals, policy),
    )


def deciding_row(signals: TriageSignals, policy: TriagePolicy) -> str:
    """The row of the console's Who answers table that sent this message to a person.

    ``topic:<name>`` for a topic's own row, or ``rule:money``, ``rule:person``
    or ``rule:unsure`` for one of the "whatever the topic" rows. It follows the
    order :func:`escalation_reason` checks, so the row named is the reason
    given. A reason with no row of its own (a language a person answers, or the
    sender asking again) is filed under the topic, the nearest row there is.
    """
    if signals.category in policy.executive_categories:
        return f"topic:{signals.category}"
    if _escalating_money(signals, policy):
        return "rule:money"
    if signals.asks_for_human or signals.says_unhelpful:
        return "rule:person"
    if signals.repeats_question or not policy.answers_language(signals.language):
        return f"topic:{signals.category}"
    if not is_confident(signals.confidence, policy):
        return "rule:unsure"
    return f"topic:{signals.category}"


def escalation_reason(signals: TriageSignals, policy: TriagePolicy) -> str:
    """One short phrase saying why a message escalated.

    Categories, codes and numbers only: this string reaches the audit record
    and the notifier, so it must not be able to carry any of the message.
    """
    if signals.category in policy.executive_categories:
        return f"executive category {signals.category}"
    if _escalating_money(signals, policy):
        return "mentions money or a commitment"
    if signals.asks_for_human:
        return "the sender asked for a person"
    if signals.says_unhelpful:
        return "the sender says the earlier answer did not help"
    if signals.repeats_question:
        return "the sender asked again what the assistant already answered"
    if signals.language not in policy.languages:
        shown = signals.language if _SAFE_CODE.match(signals.language) else "code"
        return f"unsupported language {shown}"
    if not policy.answers_language(signals.language):
        return f"language {signals.language} is handled by a person"
    if not is_confident(signals.confidence, policy):
        threshold = policy.confidence_threshold or 0.0
        return f"confidence {signals.confidence:.2f} below threshold {threshold:.2f}"
    if policy.category(signals.category) is None:
        return "an unlisted category is handled by a person"
    return f"category {signals.category} is handled by a person"


_SIGNAL_FLAGS = ("asks_for_human", "mentions_money_or_commitment")
_PRICE_FLAG = "asks_listed_price"
_PUBLISHED_MONEY_FLAG = "asks_published_money"
_FOLLOW_UP_FLAGS = ("says_unhelpful", "repeats_question")


def signals_from_payload(
    payload: object,
    policy: TriagePolicy,
    *,
    classifier: str,
    message_id: str,
    follow_up: bool = False,
) -> TriageSignals:
    """Validate a classifier's raw answer against the client's table, or raise.

    Shared by every adapter so they refuse the same things. ``asks_listed_price``
    is required, and read, only when the client's ``triage.prices`` answers
    prices; ``asks_published_money`` only when the client names
    ``triage.published_money_topics``; ``says_unhelpful`` and
    ``repeats_question`` only when ``follow_up`` says the classifier asked
    them (the conversation so far holds an answer of the assistant's). A category outside
    the table is a malformed answer, not a new category: mapping it to a
    default would let a model typo choose a tier. Exception messages carry the
    message id and the field name, never the offending value, because a model
    can echo the message into any field.
    """
    if not isinstance(payload, dict):
        raise TriageUnavailable(
            f"{classifier} returned a {type(payload).__name__} for message {message_id}"
        )
    category = payload.get("category")
    if not isinstance(category, str) or policy.category(category) is None:
        raise TriageUnavailable(f"{classifier} returned an unknown category for {message_id}")
    language = payload.get("language")
    if not isinstance(language, str) or (language not in policy.languages and language != "other"):
        raise TriageUnavailable(f"{classifier} returned an unknown language for {message_id}")

    raw_confidence = payload.get("confidence")
    if isinstance(raw_confidence, bool) or not isinstance(raw_confidence, int | float | str):
        raise TriageUnavailable(f"{classifier} returned no numeric confidence for {message_id}")
    try:
        confidence = float(raw_confidence)
    except ValueError:
        raise TriageUnavailable(
            f"{classifier} returned an unreadable confidence for {message_id}"
        ) from None
    if not math.isfinite(confidence):
        raise TriageUnavailable(f"{classifier} returned a non-finite confidence for {message_id}")

    flags: tuple[str, ...] = _SIGNAL_FLAGS
    if policy.answers_prices:
        flags = (*flags, _PRICE_FLAG)
    if policy.answers_published_money:
        flags = (*flags, _PUBLISHED_MONEY_FLAG)
    if follow_up:
        flags = (*flags, *_FOLLOW_UP_FLAGS)
    for name in flags:
        if not isinstance(payload.get(name), bool):
            raise TriageUnavailable(f"{classifier} returned a non-boolean {name} for {message_id}")

    return TriageSignals(
        category=category,
        language=language,
        confidence=max(0.0, min(1.0, confidence)),
        asks_for_human=payload["asks_for_human"],
        mentions_money_or_commitment=payload["mentions_money_or_commitment"],
        classifier=classifier,
        # Read only when the client answers prices; otherwise never asked, never trusted.
        asks_listed_price=bool(payload.get(_PRICE_FLAG)) if policy.answers_prices else False,
        asks_published_money=(
            bool(payload.get(_PUBLISHED_MONEY_FLAG)) if policy.answers_published_money else False
        ),
        # Read only when asked; a model that volunteers them unasked is not believed.
        says_unhelpful=bool(payload.get("says_unhelpful")) if follow_up else False,
        repeats_question=bool(payload.get("repeats_question")) if follow_up else False,
    )


class RetryingClassifier:
    """A classifier that retries a bounded number of times, then fails closed.

    Any exception from the inner classifier counts as unavailable, not only
    :class:`TriageUnavailable`: a bug in an adapter must lead to a person, not
    to a crash that leaves the message unhandled. The last
    :class:`TriageUnavailable`'s message is kept, since adapters keep it free
    of message text; any other exception keeps only its type name, because it
    can echo the prompt. ``sleep`` is injectable so tests never wait.
    """

    def __init__(
        self,
        inner: TriageClassifier,
        *,
        attempts: int = 3,
        backoff: tuple[float, ...] = (0.5, 2.0),
        sleep: Callable[[float], object] = time.sleep,
    ) -> None:
        if attempts < 1:
            raise ValueError("attempts must be at least 1")
        self._inner = inner
        self._attempts = attempts
        self._backoff = backoff
        self._sleep = sleep

    @property
    def name(self) -> str:
        """The inner classifier's name, so audit records name the real model."""
        return self._inner.name

    def classify(self, message: IncomingMessage) -> TriageSignals:
        """The inner classifier's signals, or :class:`TriageUnavailable` after the bound."""
        last = "TriageUnavailable"
        for attempt in range(self._attempts):
            if attempt:
                step = min(attempt - 1, len(self._backoff) - 1)
                if step >= 0:
                    self._sleep(self._backoff[step])
            try:
                return self._inner.classify(message)
            except TriageUnavailable as exc:
                last = str(exc) or "TriageUnavailable"
            except Exception as exc:
                last = type(exc).__name__
        raise TriageUnavailable(
            f"classifier {self.name} unavailable after {self._attempts} attempts for "
            f"{message.provider_message_id} (last error: {last})"
        )
