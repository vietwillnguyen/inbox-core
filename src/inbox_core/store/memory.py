"""An in-memory :class:`inbox_core.store.ConversationStore`, for tests, demos and one process.

Everything is lost when the process ends. Thread-safe within one process.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from inbox_core.crypto import FieldCipher
from inbox_core.messages import IncomingMessage
from inbox_core.quick_replies import Offer
from inbox_core.store import (
    BODY_CONTEXT,
    BOT_REPLY_ACTIONS,
    REVIEW_ACTIONS,
    SENDER_CONTEXT,
    SUBJECT_CONTEXT,
    UNCOUNTED_KINDS,
    Conversation,
    ReviewOutcome,
    StoredMessage,
    as_naive_utc,
)
from inbox_core.suggestions.types import (
    REJECTED_SKIP_DAYS,
    WRITING_STALE_AFTER_MINUTES,
    Candidate,
    FactChange,
    Status,
    SuggestionActivity,
    SuggestionView,
    Trigger,
)
from inbox_core.triage import TriageDecision, TriageSignals

__all__ = ["InMemoryConversationStore"]

_TITLE = "inbox_suggestions.title"
_KEYWORDS = "inbox_suggestions.keywords"
_ANSWER = "inbox_suggestions.answer"
_ORIGINAL = "inbox_suggestions.original"
_STALE = timedelta(minutes=WRITING_STALE_AFTER_MINUTES)
_RETRY_WAIT = timedelta(minutes=5)


@dataclass
class _Suggestion:
    id: int
    conversation_id: int
    sender_key: str
    trigger: Trigger
    reason_code: str
    inbound_message_id: int | None
    outbound_message_id: int | None
    created_at: datetime
    last_reply_at: datetime
    status: Status = "candidate"
    attempts: int = 0
    resolved_at: datetime | None = None
    claimed_at: datetime | None = None
    written_at: datetime | None = None
    decided_at: datetime | None = None
    decided_by: str | None = None
    skip_rule: str | None = None
    joined_to: int | None = None
    similar_entry: str | None = None
    fact_change: FactChange | None = None
    reject_reason: str | None = None
    language: str | None = None
    expires_on: date | None = None
    asked_count: int = 1
    question_hash: str | None = None
    title: str | None = field(default=None, repr=False)
    keywords: str | None = field(default=None, repr=False)
    answer: str | None = field(default=None, repr=False)
    original: str | None = field(default=None, repr=False)


@dataclass
class _Row:
    message: StoredMessage
    subject: str | None = field(default=None, repr=False)
    body: str | None = field(default=None, repr=False)
    sender_address: str | None = field(default=None, repr=False)


class InMemoryConversationStore:
    """Conversations and messages in dictionaries. Content is encrypted when a cipher is given."""

    def __init__(
        self,
        *,
        cipher: FieldCipher | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._cipher = cipher
        self._clock = clock
        self._lock = threading.RLock()
        self._conversations: dict[int, Conversation] = {}
        self._threads: dict[tuple[str, str], int] = {}
        self._rows: dict[int, _Row] = {}
        self._inbound: dict[tuple[str, str], int] = {}
        self._leases: dict[int, tuple[str, datetime]] = {}
        self._reminders: set[str] = set()
        self._handoff_codes: dict[int, str] = {}
        self._offers: dict[str, Offer] = {}
        self._suggestions: dict[int, _Suggestion] = {}

    def _now(self) -> datetime:
        return as_naive_utc(self._clock())

    def _conversation(self, conversation_id: int) -> Conversation:
        try:
            return self._conversations[conversation_id]
        except KeyError:
            raise KeyError(f"no conversation id={conversation_id}") from None

    def _row(self, message_id: int) -> _Row:
        try:
            return self._rows[message_id]
        except KeyError:
            raise KeyError(f"no message id={message_id}") from None

    def _seal(self, value: str | None, context: str) -> str | None:
        if self._cipher is None or value is None:
            return None
        return self._cipher.encrypt(value, context)

    def conversation_for(self, channel: str, thread_key: str, sender_key: str) -> Conversation:
        """The conversation for this thread, created if new."""
        with self._lock:
            existing = self._threads.get((channel, thread_key))
            if existing is not None:
                return self._conversations[existing]
            now = self._now()
            conversation = Conversation(
                id=len(self._conversations) + 1,
                channel=channel,
                thread_key=thread_key,
                sender_key=sender_key,
                status="bot",
                pause_reason=None,
                bot_reply_count=0,
                created_at=now,
                updated_at=now,
            )
            self._conversations[conversation.id] = conversation
            self._threads[(channel, thread_key)] = conversation.id
            return conversation

    def get_conversation(self, conversation_id: int) -> Conversation | None:
        """The conversation with this id, if any."""
        return self._conversations.get(conversation_id)

    def find_conversation(self, channel: str, thread_key: str) -> Conversation | None:
        """The conversation for this thread, if it exists."""
        with self._lock:
            found = self._threads.get((channel, thread_key))
            return None if found is None else self._conversations[found]

    def is_handled(self, channel: str, provider_message_id: str) -> bool:
        """True only when the inbound row has ``handled_at``."""
        with self._lock:
            row_id = self._inbound.get((channel, provider_message_id))
            return row_id is not None and self._rows[row_id].message.handled_at is not None

    def record_inbound(self, conversation_id: int, message: IncomingMessage) -> StoredMessage:
        """The inbound row, written now; the existing one when it was recorded before."""
        with self._lock:
            conversation = self._conversation(conversation_id)
            existing = self._inbound.get((message.channel, message.provider_message_id))
            if existing is not None:
                return self._rows[existing].message
            stored = StoredMessage(
                id=len(self._rows) + 1,
                conversation_id=conversation.id,
                channel=message.channel,
                direction="inbound",
                provider_message_id=message.provider_message_id,
                reply_to_id=None,
                action="received",
                kind=None,
                category=None,
                tier=None,
                language=None,
                confidence=None,
                classifier=None,
                shadow=None,
                sources=(),
                provider_ref=None,
                created_at=self._now(),
                handled_at=None,
                content_erased_at=None,
                has_content=self._cipher is not None,
            )
            self._rows[stored.id] = _Row(
                stored,
                subject=self._seal(message.subject, SUBJECT_CONTEXT),
                body=self._seal(message.text, BODY_CONTEXT),
                sender_address=self._seal(message.sender_address, SENDER_CONTEXT),
            )
            self._inbound[(message.channel, message.provider_message_id)] = stored.id
            return stored

    def _update(self, message_id: int, **changes: object) -> None:
        with self._lock:
            row = self._row(message_id)
            row.message = replace(row.message, **changes)  # type: ignore[arg-type]

    def record_triage(
        self, message_id: int, decision: TriageDecision, shadow: TriageSignals | None
    ) -> None:
        """Attach the decision and any shadow signals to the inbound row."""
        self._update(
            message_id,
            category=decision.category,
            tier=decision.tier,
            language=decision.language,
            confidence=float(decision.confidence),
            classifier=decision.classifier,
            shadow=shadow.as_record() if shadow else None,
        )

    def mark_handled(self, message_id: int, action: str) -> None:
        """Set the terminal action and ``handled_at``."""
        self._update(message_id, action=action, handled_at=self._now())

    def begin_outbound(
        self,
        conversation_id: int,
        *,
        reply_to_id: int,
        kind: str,
        language: str,
        text: str,
        sources: tuple[str, ...] = (),
    ) -> StoredMessage:
        """A ``pending`` outbound row, written before delivery."""
        with self._lock:
            conversation = self._conversation(conversation_id)
            stored = StoredMessage(
                id=len(self._rows) + 1,
                conversation_id=conversation.id,
                channel=conversation.channel,
                direction="outbound",
                provider_message_id=None,
                reply_to_id=reply_to_id,
                action="pending",
                kind=kind,
                category=None,
                tier=None,
                language=language,
                confidence=None,
                classifier=None,
                shadow=None,
                sources=tuple(sources),
                provider_ref=None,
                created_at=self._now(),
                handled_at=None,
                content_erased_at=None,
                has_content=self._cipher is not None,
            )
            self._rows[stored.id] = _Row(stored, body=self._seal(text, BODY_CONTEXT))
            return stored

    def finish_outbound(
        self,
        message_id: int,
        *,
        action: str,
        provider_ref: str | None,
        held_because: str = "",
        counts_as_reply: bool = True,
    ) -> None:
        """Record the outcome; a held or sent reply counts, not the identity answer or welcome."""
        with self._lock:
            row = self._row(message_id)
            row.message = replace(
                row.message,
                action=action,
                provider_ref=provider_ref,
                held_because=held_because or None,
            )
            if (
                counts_as_reply
                and action in BOT_REPLY_ACTIONS
                and row.message.kind not in UNCOUNTED_KINDS
            ):
                conversation = self._conversations[row.message.conversation_id]
                self._conversations[conversation.id] = replace(
                    conversation, bot_reply_count=conversation.bot_reply_count + 1
                )

    def get_message(self, message_id: int) -> StoredMessage | None:
        """The message with this id, if any."""
        with self._lock:
            row = self._rows.get(message_id)
            return None if row is None else row.message

    def held_for_review(self, conversation_id: int) -> tuple[StoredMessage, ...]:
        """Held outbound replies in the conversation, oldest first."""
        with self._lock:
            return tuple(
                row.message
                for row in self._rows.values()
                if row.message.conversation_id == conversation_id
                and row.message.direction == "outbound"
                and row.message.action == "held"
            )

    def claim_held(self, message_id: int) -> bool:
        """``held`` to ``reviewing``, atomically under the store's lock."""
        with self._lock:
            row = self._rows.get(message_id)
            if row is None or row.message.direction != "outbound" or row.message.action != "held":
                return False
            row.message = replace(row.message, action="reviewing")
            return True

    def resolve_review(
        self,
        message_id: int,
        *,
        outcome: ReviewOutcome,
        reviewer: str,
        provider_ref: str | None = None,
        text: str | None = None,
    ) -> None:
        """Finish a ``reviewing`` draft."""
        with self._lock:
            row = self._row(message_id)
            if row.message.action != "reviewing":
                raise ValueError(f"message id={message_id} is not being reviewed")
            if text is not None and row.message.has_content:
                row.body = self._seal(text, BODY_CONTEXT)
            row.message = replace(
                row.message,
                action=REVIEW_ACTIONS[outcome],
                review_outcome=outcome,
                reviewed_by=reviewer,
                reviewed_at=self._now(),
                provider_ref=provider_ref if provider_ref is not None else row.message.provider_ref,
            )

    def fail_review(self, message_id: int) -> None:
        """``reviewing`` to ``failed``."""
        with self._lock:
            row = self._row(message_id)
            if row.message.action == "reviewing":
                row.message = replace(row.message, action="failed")

    def expire_held(self, before: datetime, *, reviewer: str) -> int:
        """Expire held replies created before ``before``."""
        bound = as_naive_utc(before)
        with self._lock:
            now = self._now()
            expired = 0
            for row in self._rows.values():
                message = row.message
                if (
                    message.direction == "outbound"
                    and message.action == "held"
                    and message.created_at < bound
                ):
                    row.message = replace(
                        message,
                        action="expired",
                        review_outcome="expired",
                        reviewed_by=reviewer,
                        reviewed_at=now,
                    )
                    expired += 1
            return expired

    def review_outcomes_between(self, start: datetime, end: datetime) -> dict[str, int]:
        """Outcome counts over ``[start, end)`` of ``reviewed_at``."""
        low, high = as_naive_utc(start), as_naive_utc(end)
        counts: dict[str, int] = {}
        with self._lock:
            for row in self._rows.values():
                message = row.message
                outcome, at = message.review_outcome, message.reviewed_at
                if outcome and at is not None and low <= at < high:
                    counts[outcome] = counts.get(outcome, 0) + 1
        return counts

    def outbound_for(self, reply_to_id: int) -> tuple[StoredMessage, ...]:
        """Outbound rows answering this inbound row, oldest first."""
        with self._lock:
            return tuple(
                row.message for row in self._rows.values() if row.message.reply_to_id == reply_to_id
            )

    def messages_in(self, conversation_id: int) -> tuple[StoredMessage, ...]:
        """Every message in the conversation, oldest first."""
        with self._lock:
            return tuple(
                row.message
                for row in self._rows.values()
                if row.message.conversation_id == conversation_id
            )

    def _set_status(self, conversation_id: int, status: str, reason: str | None) -> None:
        with self._lock:
            conversation = self._conversation(conversation_id)
            self._conversations[conversation_id] = replace(
                conversation,
                status=status,  # type: ignore[arg-type]
                pause_reason=reason,
                updated_at=self._now(),
            )

    def pause(self, conversation_id: int, reason: str) -> None:
        """Pause after a hand-off, unless a person already owns the conversation."""
        with self._lock:
            if self._conversation(conversation_id).status == "paused_manual":
                return
            self._set_status(conversation_id, "paused_handoff", reason)

    def pause_manual(self, conversation_id: int) -> None:
        """A person replied; only :meth:`resume` undoes this."""
        self._set_status(conversation_id, "paused_manual", "a person replied in this conversation")

    def resume(self, conversation_id: int) -> None:
        """Give the conversation back to the assistant and restart its reply count."""
        with self._lock:
            self._set_status(conversation_id, "bot", None)
            conversation = self._conversation(conversation_id)
            self._conversations[conversation_id] = replace(conversation, bot_reply_count=0)

    def replies_sent_between(self, start: datetime, end: datetime) -> list[tuple[str, str]]:
        """``(sender_key, thread_key)`` for each reply sent in ``[start, end)``."""
        with self._lock:
            found = []
            for row in self._rows.values():
                message = row.message
                if message.action == "sent" and start <= message.created_at < end:
                    conversation = self._conversations[message.conversation_id]
                    found.append((conversation.sender_key, conversation.thread_key))
            return found

    def read_content(self, message_id: int) -> dict[str, str] | None:
        """Decrypted content, or None when none is held."""
        with self._lock:
            row = self._rows.get(message_id)
            if row is None or self._cipher is None or not row.message.has_content:
                return None
            ids = f"message id={message_id}"
            text = self._cipher.decrypt_optional(row.body, BODY_CONTEXT, ids=ids) or ""
            if row.message.direction == "outbound":
                return {"text": text}
            return {
                "subject": self._cipher.decrypt_optional(row.subject, SUBJECT_CONTEXT, ids=ids)
                or "",
                "text": text,
                "sender_address": self._cipher.decrypt_optional(
                    row.sender_address, SENDER_CONTEXT, ids=ids
                )
                or "",
            }

    def _erase(self, rows: Mapping[int, _Row]) -> int:
        now = self._now()
        erased = 0
        for row in rows.values():
            if not row.message.has_content:
                continue
            row.subject = row.body = row.sender_address = None
            row.message = replace(row.message, has_content=False, content_erased_at=now)
            erased += 1
        return erased

    def erase_conversation(self, conversation_id: int) -> int:
        """Delete content from every message in the conversation; keep the rows."""
        with self._lock:
            self._conversation(conversation_id)
            self._erase_suggestions(lambda r: r.conversation_id == conversation_id)
            rows = {
                key: row
                for key, row in self._rows.items()
                if row.message.conversation_id == conversation_id
            }
            return self._erase(rows)

    def acquire_lease(self, conversation_id: int, owner: str, *, ttl: timedelta) -> bool:
        """Take the lease under the store's lock."""
        with self._lock:
            if conversation_id not in self._conversations:
                return False
            now = self._now()
            held = self._leases.get(conversation_id)
            if held is not None and held[0] != owner and held[1] > now:
                return False
            self._leases[conversation_id] = (owner, now + ttl)
            return True

    def renew_lease(self, conversation_id: int, owner: str, *, ttl: timedelta) -> bool:
        """Extend the lease if still held by ``owner``."""
        with self._lock:
            held = self._leases.get(conversation_id)
            now = self._now()
            if held is None or held[0] != owner or held[1] <= now:
                return False
            self._leases[conversation_id] = (owner, now + ttl)
            return True

    def release_lease(self, conversation_id: int, owner: str) -> None:
        """Drop the lease if held by ``owner``."""
        with self._lock:
            held = self._leases.get(conversation_id)
            if held is not None and held[0] == owner:
                del self._leases[conversation_id]

    def erase_content_before(self, cutoff: datetime) -> int:
        """Delete content from every message created before ``cutoff``; keep the rows."""
        bound = as_naive_utc(cutoff)
        with self._lock:
            self._erase_suggestions(lambda r: r.created_at < bound)
            for found in [
                r
                for r in self._suggestions.values()
                if r.status == "rejected"
                and r.decided_at is not None
                and r.decided_at < self._now() - timedelta(days=REJECTED_SKIP_DAYS)
            ]:
                del self._suggestions[found.id]
            rows = {k: r for k, r in self._rows.items() if r.message.created_at < bound}
            return self._erase(rows)

    def erase_sender(self, sender_key: str) -> int:
        """Delete content from every message in this sender's conversations."""
        with self._lock:
            ids = {c.id for c in self._conversations.values() if c.sender_key == sender_key}
            self._erase_suggestions(lambda r: r.sender_key == sender_key)
            rows = {k: r for k, r in self._rows.items() if r.message.conversation_id in ids}
            return self._erase(rows)

    def held_before(self, before: datetime) -> tuple[StoredMessage, ...]:
        """Held outbound replies created before ``before``, oldest first."""
        bound = as_naive_utc(before)
        with self._lock:
            return tuple(
                row.message
                for row in sorted(self._rows.values(), key=lambda r: r.message.id)
                if row.message.direction == "outbound"
                and row.message.action == "held"
                and row.message.created_at < bound
            )

    def paused_before(self, before: datetime) -> tuple[Conversation, ...]:
        """Conversations paused after a hand-off since before ``before``, oldest first."""
        bound = as_naive_utc(before)
        with self._lock:
            return tuple(
                sorted(
                    (
                        c
                        for c in self._conversations.values()
                        if c.status == "paused_handoff" and c.updated_at < bound
                    ),
                    key=lambda c: (c.updated_at, c.id),
                )
            )

    def claim_reminder(self, key: str) -> bool:
        """Claim ``key``; False if it was already claimed."""
        if not key or len(key) > 160:
            raise ValueError("a reminder key must be 1 to 160 characters")
        with self._lock:
            if key in self._reminders:
                return False
            self._reminders.add(key)
            return True

    def release_reminder(self, key: str) -> None:
        """Give ``key`` back."""
        with self._lock:
            self._reminders.discard(key)

    # ---- suggestions (inbox_core.suggestions.types.SuggestionStore) ------------------------

    def _erase_suggestions(self, matches: Callable[[_Suggestion], bool]) -> None:
        for found in [r for r in self._suggestions.values() if matches(r)]:
            if found.status in ("candidate", "writing", "waiting", "skipped"):
                del self._suggestions[found.id]
            else:
                if found.status == "rejected":
                    found.title = found.keywords = found.answer = None
                found.original = None
                found.sender_key = ""

    def record_offer(
        self,
        provider_ref: str,
        conversation_id: int,
        version: int,
        items: tuple[tuple[str, str], ...],
        language: str,
    ) -> None:
        """Keep a quick reply menu, by the id of the message that carried it."""
        with self._lock:
            self._offers.setdefault(
                provider_ref,
                Offer(provider_ref, conversation_id, version, items, language, self._now()),
            )

    def offer_by_ref(self, provider_ref: str) -> Offer | None:
        """The menu carried by this message, if this service sent one."""
        with self._lock:
            return self._offers.get(provider_ref)

    def latest_offer(self, conversation_id: int) -> Offer | None:
        """The conversation's newest menu, if any."""
        with self._lock:
            found = [o for o in self._offers.values() if o.conversation_id == conversation_id]
            return max(found, key=lambda o: o.created_at, default=None)

    def record_handoff_code(self, message_id: int, conversation_id: int, code: str) -> None:
        """Remember why a message was handed off; the first code recorded stays."""
        with self._lock:
            self._handoff_codes.setdefault(message_id, code)

    def handoff_code(self, message_id: int) -> str | None:
        """The hand-off code recorded for this message, if any."""
        with self._lock:
            return self._handoff_codes.get(message_id)

    def has_row(self, conversation_id: int) -> bool:
        """Whether this conversation has a suggestion row of any status."""
        with self._lock:
            return any(r.conversation_id == conversation_id for r in self._suggestions.values())

    def _of(self, conversation_id: int) -> _Suggestion | None:
        return next(
            (r for r in self._suggestions.values() if r.conversation_id == conversation_id), None
        )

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
        """Add the conversation's one row; False when it already has one."""
        with self._lock:
            if self._of(conversation_id) is not None:
                return False
            moment = as_naive_utc(at)
            number = max(self._suggestions, default=0) + 1
            self._suggestions[number] = _Suggestion(
                id=number,
                conversation_id=conversation_id,
                sender_key=sender_key,
                trigger=trigger,
                reason_code=reason_code,
                inbound_message_id=inbound_message_id,
                outbound_message_id=outbound_message_id,
                created_at=moment,
                last_reply_at=moment,
                original=self._seal(original, _ORIGINAL),
            )
            return True

    def touch(self, conversation_id: int, at: datetime) -> None:
        """Move the quiet period's start of a candidate to ``at``."""
        with self._lock:
            found = self._of(conversation_id)
            if found is not None and found.status == "candidate":
                found.last_reply_at = max(found.last_reply_at, as_naive_utc(at))

    def mark_resolved(self, conversation_id: int, at: datetime) -> bool:
        """The conversation was resolved: its candidate is due now."""
        with self._lock:
            found = self._of(conversation_id)
            if found is None or found.status != "candidate":
                return False
            found.resolved_at = as_naive_utc(at)
            return True

    def _candidate(self, found: _Suggestion) -> Candidate:
        original = (
            self._cipher.decrypt(found.original, _ORIGINAL)
            if self._cipher is not None and found.original is not None
            else None
        )
        return Candidate(
            id=found.id,
            conversation_id=found.conversation_id,
            trigger=found.trigger,
            reason_code=found.reason_code,
            inbound_message_id=found.inbound_message_id,
            outbound_message_id=found.outbound_message_id,
            created_at=found.created_at,
            last_reply_at=found.last_reply_at,
            resolved_at=found.resolved_at,
            attempts=found.attempts,
            original=original,
        )

    def due(self, now: datetime, *, quiet_hours: float, limit: int = 20) -> tuple[Candidate, ...]:
        """Candidates resolved or quiet long enough, and ``writing`` ones nobody finished."""
        moment = as_naive_utc(now)
        quiet = moment - timedelta(hours=quiet_hours)
        with self._lock:
            ready = [
                r
                for r in sorted(self._suggestions.values(), key=lambda r: r.id)
                if (
                    r.status == "candidate"
                    and (r.resolved_at is not None or r.last_reply_at <= quiet)
                    and (r.claimed_at is None or r.claimed_at <= moment - _RETRY_WAIT)
                )
                or (
                    r.status == "writing"
                    and r.claimed_at is not None
                    and r.claimed_at <= moment - _STALE
                )
            ]
            return tuple(self._candidate(r) for r in ready[:limit])

    def claim(self, suggestion_id: int, now: datetime) -> bool:
        """Take a candidate under the store's lock, so one worker wins."""
        moment = as_naive_utc(now)
        with self._lock:
            found = self._suggestions.get(suggestion_id)
            if found is None:
                return False
            stale = (
                found.status == "writing"
                and found.claimed_at is not None
                and found.claimed_at <= moment - _STALE
            )
            if found.status != "candidate" and not stale:
                return False
            found.status = "writing"
            found.claimed_at = moment
            return True

    def retry_later(self, suggestion_id: int, now: datetime) -> int:
        """Return a claimed candidate to the queue, counting the attempt."""
        with self._lock:
            found = self._suggestions.get(suggestion_id)
            if found is None:
                return 0
            if found.status == "writing":
                found.status = "candidate"
                found.attempts += 1
                found.claimed_at = as_naive_utc(now)
            return found.attempts

    def finish_skipped(
        self, suggestion_id: int, rule: str, now: datetime, *, joined_to: int | None = None
    ) -> None:
        """Keep nothing: the row stays as a record that this conversation was handled."""
        with self._lock:
            found = self._suggestions[suggestion_id]
            found.status = "skipped"
            found.skip_rule = rule
            found.joined_to = joined_to
            found.original = None
            found.written_at = as_naive_utc(now)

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
        """Keep the entry, encrypted, for an administrator. Needs a cipher."""
        if self._cipher is None:
            raise RuntimeError("suggestions are kept only with an encryption key")
        with self._lock:
            found = self._suggestions[suggestion_id]
            found.status = "waiting"
            found.written_at = as_naive_utc(now)
            found.language = language or None
            found.fact_change = fact_change
            found.similar_entry = similar_entry
            found.expires_on = expires_on
            found.question_hash = question_hash or None
            found.title = self._seal(title, _TITLE)
            found.keywords = self._seal(json.dumps(list(keywords)), _KEYWORDS)
            found.answer = self._seal(answer, _ANSWER)
            found.original = None

    def join(self, suggestion_id: int) -> None:
        """Raise a waiting suggestion's asked count."""
        with self._lock:
            found = self._suggestions.get(suggestion_id)
            if found is not None and found.status == "waiting":
                found.asked_count += 1

    def _view(self, found: _Suggestion) -> SuggestionView:
        cipher = self._cipher
        title = answer = None
        keywords: tuple[str, ...] = ()
        if cipher is not None and found.title is not None:
            title = cipher.decrypt(found.title, _TITLE)
            answer = cipher.decrypt_optional(found.answer, _ANSWER)
            raw = cipher.decrypt_optional(found.keywords, _KEYWORDS)
            keywords = tuple(json.loads(raw)) if raw else ()
        return SuggestionView(
            id=found.id,
            conversation_id=found.conversation_id,
            trigger=found.trigger,
            reason_code=found.reason_code,
            status=found.status,
            asked_count=found.asked_count,
            created_at=found.created_at,
            last_reply_at=found.last_reply_at,
            written_at=found.written_at,
            decided_at=found.decided_at,
            decided_by=found.decided_by,
            skip_rule=found.skip_rule,
            joined_to=found.joined_to,
            similar_entry=found.similar_entry,
            fact_change=found.fact_change,
            reject_reason=found.reject_reason,
            language=found.language,
            expires_on=found.expires_on,
            title=title,
            keywords=keywords,
            answer=answer,
        )

    def waiting(self) -> tuple[SuggestionView, ...]:
        """Every waiting suggestion, most asked first."""
        with self._lock:
            rows = [r for r in self._suggestions.values() if r.status == "waiting"]
            rows.sort(key=lambda r: (-r.asked_count, -r.id))
            return tuple(self._view(r) for r in rows)

    def list(self, status: Status | None = None) -> tuple[SuggestionView, ...]:
        """Suggestions, newest first, optionally of one status."""
        with self._lock:
            rows = [r for r in self._suggestions.values() if status is None or r.status == status]
            rows.sort(key=lambda r: -r.id)
            return tuple(self._view(r) for r in rows)

    def get(self, suggestion_id: int) -> SuggestionView | None:
        """One suggestion, if it exists."""
        with self._lock:
            found = self._suggestions.get(suggestion_id)
            return None if found is None else self._view(found)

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
        """Replace a waiting suggestion's text."""
        with self._lock:
            found = self._suggestions.get(suggestion_id)
            if found is None or found.status != "waiting":
                return False
            found.title = self._seal(title, _TITLE)
            found.keywords = self._seal(json.dumps(list(keywords)), _KEYWORDS)
            found.answer = self._seal(answer, _ANSWER)
            found.expires_on = expires_on
            found.question_hash = question_hash or None
            return True

    def decide(
        self,
        suggestion_id: int,
        status: Literal["approved", "rejected"],
        *,
        by: str,
        now: datetime,
        reason: str | None = None,
    ) -> bool:
        """Approve or reject a waiting suggestion, once."""
        with self._lock:
            found = self._suggestions.get(suggestion_id)
            if found is None or found.status != "waiting":
                return False
            found.status = status
            found.decided_by = by[:64]
            found.decided_at = as_naive_utc(now)
            found.reject_reason = reason
            return True

    def activity(self, since: datetime, until: datetime) -> SuggestionActivity:
        """Suggestions found and closed in the window, and the ones waiting now."""
        low, high = as_naive_utc(since), as_naive_utc(until)
        with self._lock:
            rows = list(self._suggestions.values())
        return SuggestionActivity(
            found=sum(
                1
                for r in rows
                if r.written_at is not None
                and low <= r.written_at <= high
                and (r.status in ("waiting", "approved", "rejected") or r.joined_to is not None)
            ),
            closed=sum(
                1
                for r in rows
                if r.status == "approved"
                and r.decided_at is not None
                and low <= r.decided_at <= high
            ),
            waiting=sum(1 for r in rows if r.status == "waiting"),
        )

    def rejected_since(self, digests: Sequence[str], since: datetime) -> bool:
        """Whether a question with one of these digests was rejected after ``since``."""
        if not digests:
            return False
        bound = as_naive_utc(since)
        with self._lock:
            return any(
                r.status == "rejected"
                and r.question_hash in digests
                and r.decided_at is not None
                and r.decided_at >= bound
                for r in self._suggestions.values()
            )
