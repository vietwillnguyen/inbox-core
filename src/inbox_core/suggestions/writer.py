"""Writing a suggestion once a counted reply's conversation is finished.

:meth:`SuggestionWriter.write_due` takes every candidate whose conversation was resolved, or in
which nobody has written for the quiet period (24 hours), and for each makes one model call:

1. read the handed-off message from the encrypted store and the person's own messages from
   the conversation (:class:`EvidenceReader`, which the Chatwoot service backs with its
   history token);
2. ask the model for one entry, or for ``one_off``;
3. check it in code (:mod:`inbox_core.suggestions.checks`); a failure keeps nothing and logs
   only the rule's name;
4. skip a question rejected in the last 90 days, matched by a keyed hash of its title;
5. join an entry already waiting when their keywords overlap enough, which raises its asked
   count instead of making a second;
6. flag a close match to an entry the assistant already has;
7. keep the entry, encrypted, for an administrator.

Everything logged is an id, a trigger, a rule name or a count. A conversation whose model
call fails is tried again at the next sweep, three times at most.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol, runtime_checkable

from inbox_core.config import ClientConfig
from inbox_core.knowledge import Retriever, fold
from inbox_core.store import ConversationStore, as_naive_utc
from inbox_core.suggestions.checks import Failed, check_entry, digests_of
from inbox_core.suggestions.triggers import QUIET_HOURS
from inbox_core.suggestions.types import (
    REJECTED_SKIP_DAYS,
    Candidate,
    Suggester,
    SuggestionRequest,
    SuggestionStore,
    SuggestionUnavailable,
)

__all__ = [
    "JOIN_THRESHOLD",
    "MAX_ATTEMPTS",
    "EvidenceReader",
    "EvidenceUnavailable",
    "PersonWords",
    "SuggestionWriter",
    "WriteReport",
    "keyword_overlap",
]

logger = logging.getLogger("inbox_core.suggestions")

JOIN_THRESHOLD = 0.5
"""The share of two entries' keywords that must agree for the newer to join the older."""
MAX_ATTEMPTS = 3


class EvidenceUnavailable(RuntimeError):  # noqa: N818 - the established naming of this package
    """The conversation could not be read. Carries no text."""


@dataclass(frozen=True)
class PersonWords:
    """The people's own messages after a point in a conversation, and the names to remove.

    ``replies`` are staff messages only, oldest first: never the visitor's, the bot's or a
    private note. ``names`` are the visitor's and every agent's name from the conversation.
    """

    replies: tuple[str, ...] = field(repr=False)
    names: tuple[str, ...] = field(repr=False)


@runtime_checkable
class EvidenceReader(Protocol):
    """Reads a conversation's people's messages, through a token that may list messages."""

    def person_words(self, thread_key: str, *, after_message: str | None) -> PersonWords:
        """Staff messages after the message with this provider id; may raise EvidenceUnavailable."""
        ...


@dataclass
class WriteReport:
    """What one sweep did, as counts by outcome (``waiting``, ``joined``, a rule name, ...)."""

    outcomes: Counter[str] = field(default_factory=Counter)

    def to_dict(self) -> dict[str, int]:
        """A JSON-ready dictionary of counts."""
        return dict(sorted(self.outcomes.items()))


def keyword_overlap(first: Sequence[str], second: Sequence[str]) -> float:
    """The share of folded keywords two entries have in common (Jaccard), 0 to 1."""
    a = {fold(k).strip() for k in first if k.strip()}
    b = {fold(k).strip() for k in second if k.strip()}
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


class SuggestionWriter:
    """Turns due candidates into waiting suggestions. Safe to run from several workers."""

    def __init__(
        self,
        *,
        suggestions: SuggestionStore,
        store: ConversationStore,
        suggester: Suggester,
        evidence: EvidenceReader,
        config: Callable[[], ClientConfig],
        cipher: object,
        retriever: Callable[[], Retriever | None] = lambda: None,
        min_score: float = 2.0,
        quiet_hours: float = QUIET_HOURS,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._suggestions = suggestions
        self._store = store
        self._suggester = suggester
        self._evidence = evidence
        self._config = config
        self._cipher = cipher
        self._retriever = retriever
        self._min_score = min_score
        self._quiet_hours = quiet_hours
        self._clock = clock

    def write_due(self, limit: int = 20) -> WriteReport:
        """Write each candidate that is due, at most ``limit`` of them."""
        report = WriteReport()
        now = as_naive_utc(self._clock())
        for candidate in self._suggestions.due(now, quiet_hours=self._quiet_hours, limit=limit):
            if not self._suggestions.claim(candidate.id, now):
                continue
            report.outcomes[self._write(candidate, now)] += 1
        return report

    def _skip(self, candidate: Candidate, rule: str, now: datetime) -> str:
        self._suggestions.finish_skipped(candidate.id, rule, now)
        logger.info("suggestion %s: kept nothing (%s)", candidate.id, rule)
        return rule

    def _retry(self, candidate: Candidate, why: str, now: datetime) -> str:
        attempts = self._suggestions.retry_later(candidate.id, now)
        if attempts >= MAX_ATTEMPTS:
            return self._skip(candidate, why, now)
        logger.info("suggestion %s: will try again (%s)", candidate.id, why)
        return "retry"

    def _write(self, candidate: Candidate, now: datetime) -> str:
        try:
            return self._write_once(candidate, now)
        except Exception as exc:
            logger.warning("suggestion %s: failed (%s)", candidate.id, type(exc).__name__)
            return self._retry(candidate, "error", now)

    def _write_once(self, candidate: Candidate, now: datetime) -> str:
        config = self._config()
        conversation = self._store.get_conversation(candidate.conversation_id)
        inbound = (
            self._store.get_message(candidate.inbound_message_id)
            if candidate.inbound_message_id is not None
            else None
        )
        if conversation is None or inbound is None:
            return self._skip(candidate, "no_message", now)
        asked = self._store.read_content(inbound.id)
        if asked is None:
            return self._skip(candidate, "content_erased", now)
        try:
            words = self._evidence.person_words(
                conversation.thread_key, after_message=inbound.provider_message_id
            )
        except EvidenceUnavailable:
            return self._retry(candidate, "history_unavailable", now)

        replies = words.replies
        original = candidate.original
        if candidate.trigger == "edited_fact":
            sent = (
                self._store.read_content(candidate.outbound_message_id)
                if candidate.outbound_message_id is not None
                else None
            )
            replies = (sent["text"],) if sent else ()
        elif candidate.trigger == "after_auto" and candidate.outbound_message_id is not None:
            earlier = self._store.read_content(candidate.outbound_message_id)
            original = earlier["text"] if earlier else None
        if not replies:
            return self._skip(candidate, "no_reply_text", now)
        if candidate.trigger in ("edited_fact", "after_auto") and not original:
            return self._skip(candidate, "content_erased", now)

        request = SuggestionRequest(
            trigger=candidate.trigger,
            question=asked["text"],
            replies=replies,
            original=original,
            languages=dict(config.triage.languages),
            organisation=config.organisation.name,
        )
        try:
            draft = self._suggester.suggest(request)
        except SuggestionUnavailable:
            return self._retry(candidate, "model_unavailable", now)
        if draft.one_off:
            return self._skip(candidate, "one_off", now)
        if candidate.trigger in ("edited_fact", "after_auto") and draft.fact == "none":
            return self._skip(candidate, "no_fact_change", now)

        today = now.replace(tzinfo=UTC).astimezone(config.delivery.zone).date()
        try:
            entry = check_entry(
                draft, config=config, replies=replies, names=words.names, today=today
            )
        except Failed as failed:
            return self._skip(candidate, failed.rule, now)

        digests = digests_of(self._cipher, entry.title)
        since = now - timedelta(days=REJECTED_SKIP_DAYS)
        if digests and self._suggestions.rejected_since(digests, since):
            return self._skip(candidate, "rejected_before", now)
        # A reworded title defeats the hash; a rejected entry whose text is still kept is
        # also matched by its keywords. After erasure only the hash is left.
        for rejected in self._suggestions.list("rejected"):
            if (
                rejected.decided_at is not None
                and rejected.decided_at >= since
                and keyword_overlap(rejected.keywords, entry.keywords) >= JOIN_THRESHOLD
            ):
                return self._skip(candidate, "rejected_before", now)
        for waiting in self._suggestions.waiting():
            if (
                waiting.id != candidate.id
                and keyword_overlap(waiting.keywords, entry.keywords) >= JOIN_THRESHOLD
            ):
                self._suggestions.join(waiting.id)
                self._suggestions.finish_skipped(candidate.id, "joined", now, joined_to=waiting.id)
                logger.info("suggestion %s: joined %s", candidate.id, waiting.id)
                return "joined"
        self._suggestions.finish_waiting(
            candidate.id,
            now,
            title=entry.title,
            keywords=entry.keywords,
            answer=entry.answer,
            language=draft.language,
            fact_change=draft.fact
            if candidate.trigger in ("edited_fact", "after_auto")
            else "none",
            similar_entry=self._similar(entry.title, entry.keywords),
            expires_on=entry.expires_on,
            question_hash=digests[0] if digests else "",
        )
        logger.info("suggestion %s: waiting (%s)", candidate.id, candidate.trigger)
        return "waiting"

    def _similar(self, title: str, keywords: Sequence[str]) -> str | None:
        retriever = self._retriever()
        if retriever is None:
            return None
        found = retriever.search(f"{title}\n{' '.join(keywords)}", limit=1)
        if found and (found[0].score >= self._min_score or found[0].phrase_match):
            return found[0].entry.id
        return None
