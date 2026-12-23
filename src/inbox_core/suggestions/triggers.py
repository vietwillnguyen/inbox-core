"""Which person's reply counts, decided in code from the conversation's own record.

A reply counts when it fills a gap in the knowledge, never when the client's table sends that
question to people anyway. Four kinds count, each a :data:`inbox_core.suggestions.types.Trigger`:

``handoff_gap``
    A person answered a message the assistant handed off because its knowledge lacked the
    answer: the handler's hand-off code is ``low_score``, ``context_insufficient`` or
    ``nothing_cited`` (:data:`inbox_core.handlers.MISSING_KNOWLEDGE_CODES`).
``discarded_own``
    A person discarded a held draft and wrote their own reply.
``edited_fact``
    A person sent a held draft edited. Whether the edit added or corrected a fact is the
    model's report, read when the suggestion is written.
``after_auto``
    A person wrote after an answer the assistant had sent alone.

Never counted: a hand-off whose code is anything else (the categories the table gives people,
outages, caps, guards, a failed model), a reply with no such event before it, private notes and
the bot's own posts (the service never reports them as a person's reply), and replies by email
from a mailbox Chatwoot does not see. A conversation counts at most once.

A counted reply opens a candidate; the suggestion is written when the conversation is
resolved, or once nobody has written in it for 24 hours.
"""

from __future__ import annotations

import logging
from datetime import datetime

from inbox_core.handlers import MISSING_KNOWLEDGE_CODES
from inbox_core.store import Conversation, ConversationStore
from inbox_core.suggestions.types import SuggestionStore, Trigger

__all__ = [
    "FIXED_REPLY_KINDS",
    "QUIET_HOURS",
    "count_edited_send",
    "count_person_reply",
    "record_hand_off_code",
]

logger = logging.getLogger("inbox_core.suggestions")

QUIET_HOURS = 24.0
"""Hours after a person's last reply that a suggestion is written, if nobody resolves it."""

FIXED_REPLY_KINDS = frozenset({"holding", "still_waiting", "identity"})
"""Outbound kinds that are the client's fixed text, which no person corrects as an answer."""


def record_hand_off_code(
    suggestions: SuggestionStore, *, message_id: int, conversation_id: int, code: str
) -> None:
    """Remember a hand-off for missing knowledge; any other code is not kept."""
    if code in MISSING_KNOWLEDGE_CODES:
        suggestions.record_handoff_code(message_id, conversation_id, code)


def count_person_reply(
    suggestions: SuggestionStore,
    store: ConversationStore,
    conversation: Conversation,
    at: datetime,
) -> Trigger | None:
    """Count a person's reply in ``conversation``, once; the trigger it opened, else None.

    A later reply in a conversation that already has a candidate only moves the quiet period.
    """
    if suggestions.has_row(conversation.id):
        suggestions.touch(conversation.id, at)
        return None
    for message in reversed(store.messages_in(conversation.id)):
        if message.direction == "inbound" and message.action == "handed_off":
            code = suggestions.handoff_code(message.id)
            if code not in MISSING_KNOWLEDGE_CODES:
                return None
            return _open(suggestions, conversation, "handoff_gap", code or "", message.id, None, at)
        if message.direction != "outbound" or message.reply_to_id is None:
            continue
        if message.kind in FIXED_REPLY_KINDS:
            continue
        if message.review_outcome == "discarded":
            return _open(
                suggestions, conversation, "discarded_own", "", message.reply_to_id, message.id, at
            )
        if message.review_outcome is None and message.action == "sent":
            return _open(
                suggestions, conversation, "after_auto", "", message.reply_to_id, message.id, at
            )
        if message.review_outcome is not None:
            return None
    return None


def count_edited_send(
    suggestions: SuggestionStore,
    store: ConversationStore,
    *,
    draft_id: int,
    original: str,
    at: datetime,
) -> bool:
    """Count a held draft a person sent edited. True when it opened a candidate."""
    sent = store.get_message(draft_id)
    if sent is None or sent.reply_to_id is None:
        return False
    conversation = store.get_conversation(sent.conversation_id)
    if conversation is None:
        return False
    if suggestions.has_row(conversation.id):
        suggestions.touch(conversation.id, at)
        return False
    return suggestions.open_candidate(
        conversation.id,
        conversation.sender_key,
        trigger="edited_fact",
        reason_code="",
        inbound_message_id=sent.reply_to_id,
        outbound_message_id=sent.id,
        original=original,
        at=at,
    )


def _open(
    suggestions: SuggestionStore,
    conversation: Conversation,
    trigger: Trigger,
    code: str,
    inbound_id: int | None,
    outbound_id: int | None,
    at: datetime,
) -> Trigger | None:
    opened = suggestions.open_candidate(
        conversation.id,
        conversation.sender_key,
        trigger=trigger,
        reason_code=code,
        inbound_message_id=inbound_id,
        outbound_message_id=outbound_id,
        original=None,
        at=at,
    )
    if opened:
        logger.info("conversation %s: a reply counted (%s)", conversation.id, trigger)
        return trigger
    return None
