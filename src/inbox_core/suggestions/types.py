"""What a suggested answer is, what the store keeps of it, and what may call the model.

A suggestion is one question-and-answer entry written from a person's own reply
to something the assistant could not answer. Only ids, codes, counts and times
are plain; the title, keywords and answer, and the draft an edit replaced, are
stored encrypted (:class:`SuggestionStore`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal, Protocol, runtime_checkable

__all__ = [
    "REJECTED_SKIP_DAYS",
    "REJECT_REASONS",
    "TRIGGERS",
    "WRITING_STALE_AFTER_MINUTES",
    "Candidate",
    "FactChange",
    "NoHomeError",
    "RejectReason",
    "Status",
    "Suggester",
    "SuggestionActivity",
    "SuggestionDraft",
    "SuggestionRequest",
    "SuggestionStore",
    "SuggestionUnavailable",
    "SuggestionView",
    "Trigger",
]

Trigger = Literal["handoff_gap", "discarded_own", "edited_fact", "after_auto"]
"""The reply kinds that can make a suggestion: a person answering after a hand-off for
missing knowledge, writing their own reply after discarding a held draft, sending a held
draft edited, or correcting an answer the assistant sent alone."""

TRIGGERS: tuple[Trigger, ...] = ("handoff_gap", "discarded_own", "edited_fact", "after_auto")

Status = Literal["candidate", "writing", "waiting", "approved", "rejected", "skipped"]
"""``candidate``: a reply counted and nothing is written yet. ``writing``: claimed by a worker.
``waiting``: written, for an administrator. ``approved`` and ``rejected``: decided.
``skipped``: nothing was kept; ``skip_rule`` says which rule stopped it."""

FactChange = Literal["added", "corrected", "none"]

RejectReason = Literal["wrong", "one_off", "already_covered"]
REJECT_REASONS: tuple[RejectReason, ...] = ("wrong", "one_off", "already_covered")

REJECTED_SKIP_DAYS = 90
"""How long a rejected question is not suggested again, and how long its hash is kept."""

WRITING_STALE_AFTER_MINUTES = 30
"""A candidate claimed longer ago than this is taken by the next sweep: its worker died."""


class SuggestionUnavailable(RuntimeError):  # noqa: N818 - the established naming of this package
    """The model call could not be made or answered. Carries no text."""


class NoHomeError(RuntimeError):
    """Approved answers have nowhere to live yet, so nothing can be approved."""


@dataclass(frozen=True)
class Candidate:
    """A counted reply waiting to be written. Holds no text but the draft an edit replaced.

    ``inbound_message_id`` is the store's row for the message the person answered (the
    handed-off message, or the one a draft or sent answer was for). ``outbound_message_id``
    is the held draft or sent answer the reply followed, when there was one. ``original`` is
    the draft text an edit replaced, kept because the store overwrites it on sending.
    """

    id: int
    conversation_id: int
    trigger: Trigger
    reason_code: str
    inbound_message_id: int | None
    outbound_message_id: int | None
    created_at: datetime
    last_reply_at: datetime
    resolved_at: datetime | None
    attempts: int
    original: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class SuggestionView:
    """One suggestion as the store holds it; the three texts are None once erased or unwritten."""

    id: int
    conversation_id: int
    trigger: Trigger
    reason_code: str
    status: Status
    asked_count: int
    created_at: datetime
    last_reply_at: datetime
    written_at: datetime | None
    decided_at: datetime | None
    decided_by: str | None
    skip_rule: str | None
    joined_to: int | None
    similar_entry: str | None
    fact_change: FactChange | None
    reject_reason: str | None
    language: str | None
    expires_on: date | None
    title: str | None = field(default=None, repr=False)
    keywords: tuple[str, ...] = field(default=(), repr=False)
    answer: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class SuggestionActivity:
    """Counts for the Overview: no text, only how many.

    ``found`` is the suggestions written, plus the repeats that joined a waiting one, in the
    window; ``closed`` the ones approved in the window; ``waiting`` the ones waiting now.
    """

    found: int
    closed: int
    waiting: int


@dataclass(frozen=True)
class SuggestionRequest:
    """What the one model call is given.

    ``question`` is the handed-off (or answered) message, ``replies`` the person's own
    messages after it, in order. ``original`` is the draft or answer a person edited or
    corrected, for the two triggers that have one. ``languages`` maps a language code to its
    name, the client's own list.
    """

    trigger: Trigger
    question: str = field(repr=False)
    replies: tuple[str, ...] = field(repr=False)
    original: str | None = field(repr=False)
    languages: Mapping[str, str]
    organisation: str


@dataclass(frozen=True)
class SuggestionDraft:
    """What the model returned: one entry, or the case is a one-off.

    ``fact`` says, for an edited draft or a correction, whether the person added or corrected a
    fact the original lacked, or neither.
    """

    one_off: bool
    title: str = field(default="", repr=False)
    keywords: tuple[str, ...] = field(default=(), repr=False)
    answer: str = field(default="", repr=False)
    language: str = ""
    fact: FactChange = "none"


@runtime_checkable
class Suggester(Protocol):
    """Writes one entry from a person's reply: the single billed call, purpose ``suggestion``."""

    def suggest(self, request: SuggestionRequest) -> SuggestionDraft:
        """The entry, or ``one_off``. Raises :class:`SuggestionUnavailable` rather than guess."""
        ...


@runtime_checkable
class SuggestionStore(Protocol):
    """Where counted replies and suggestions are kept. Every text is stored encrypted.

    Every write is durable when it returns. A conversation has at most one row, so at most
    one suggestion; every method keyed by a conversation is a no-op or ``None`` without one.
    """

    def record_handoff_code(self, message_id: int, conversation_id: int, code: str) -> None:
        """Remember why the assistant handed this message off, as a hand-off code."""
        ...

    def handoff_code(self, message_id: int) -> str | None:
        """The code recorded for this message, or None."""
        ...

    def open_candidate(
        self,
        conversation_id: int,
        sender_key: str,
        *,
        trigger: Trigger,
        reason_code: str,
        inbound_message_id: int | None,
        outbound_message_id: int | None,
        original: str | None,
        at: datetime,
    ) -> bool:
        """Count a reply for this conversation. False when it already has a row."""
        ...

    def has_row(self, conversation_id: int) -> bool:
        """Whether this conversation already has a row, of any status."""
        ...

    def touch(self, conversation_id: int, at: datetime) -> None:
        """A person replied again: move the quiet period's start to ``at``."""
        ...

    def mark_resolved(self, conversation_id: int, at: datetime) -> bool:
        """The conversation was resolved: its candidate is due now. False without one."""
        ...

    def due(self, now: datetime, *, quiet_hours: float, limit: int = 20) -> tuple[Candidate, ...]:
        """Candidates resolved, or quiet for ``quiet_hours``, plus stale ``writing`` ones."""
        ...

    def claim(self, suggestion_id: int, now: datetime) -> bool:
        """Move a candidate to ``writing``, once, across processes. False if it was taken."""
        ...

    def retry_later(self, suggestion_id: int, now: datetime) -> int:
        """Put a claimed candidate back and count the attempt. Returns the attempts so far."""
        ...

    def finish_skipped(
        self, suggestion_id: int, rule: str, now: datetime, *, joined_to: int | None = None
    ) -> None:
        """Keep nothing: the rule that stopped this suggestion, and where it joined."""
        ...

    def finish_waiting(
        self,
        suggestion_id: int,
        now: datetime,
        *,
        title: str,
        keywords: Sequence[str],
        answer: str,
        language: str,
        fact_change: FactChange,
        similar_entry: str | None,
        expires_on: date | None,
        question_hash: str,
    ) -> None:
        """Keep the written entry for an administrator."""
        ...

    def join(self, suggestion_id: int) -> None:
        """Raise a waiting suggestion's asked count by one."""
        ...

    def waiting(self) -> tuple[SuggestionView, ...]:
        """Every waiting suggestion with its text, newest asked first."""
        ...

    def list(self, status: Status | None = None) -> tuple[SuggestionView, ...]:
        """Suggestions with their text, newest first, optionally of one status."""
        ...

    def get(self, suggestion_id: int) -> SuggestionView | None:
        """One suggestion with its text, if it exists."""
        ...

    def edit(
        self,
        suggestion_id: int,
        *,
        title: str,
        keywords: Sequence[str],
        answer: str,
        expires_on: date | None,
        question_hash: str,
    ) -> bool:
        """Replace a waiting suggestion's text. False unless it is waiting."""
        ...

    def decide(
        self,
        suggestion_id: int,
        status: Literal["approved", "rejected"],
        *,
        by: str,
        now: datetime,
        reason: str | None = None,
    ) -> bool:
        """Approve or reject a waiting suggestion, once. False unless it is waiting."""
        ...

    def activity(self, since: datetime, until: datetime) -> SuggestionActivity:
        """How many suggestions were found and closed between ``since`` and ``until``, and wait."""
        ...

    def rejected_since(self, digests: Sequence[str], since: datetime) -> bool:
        """Whether a suggestion with one of these question digests was rejected after ``since``."""
        ...
