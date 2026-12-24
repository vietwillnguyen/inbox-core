"""Chatwoot's side of delivery and hand-off.

:class:`ChatwootReplySink` is the core's :class:`inbox_core.delivery.ReplySink`
for Chatwoot. ``send_to_public`` posts a reply in the conversation (the
``thread_key`` is Chatwoot's conversation display id) with the bot's token.
A reply too long for one Instagram or Messenger message goes out in parts
(:func:`inbox_core.chatwoot.meta.split_reply`); the conversation's channel is
read from Chatwoot only for a reply long enough to need it. Chatwoot sends
each message to Meta from its own job queue, several at a time, so two parts
posted together could reach the visitor in either order: before posting the
next part, the sink reads the conversation until Chatwoot reports the last
one passed to Meta (it then holds Meta's message id), for at most
:data:`PART_POLLS` reads. If Meta refused a part, or Chatwoot refuses one
after the first went out, the rest are not sent and a staff note says the
answer was cut short: raising then would make the core retry and send the
first parts twice.
``hold_for_review`` sends nothing: the held reply is already in the core's
store, encrypted, and the draft tab reads it from there; the pipeline's
review hand-off (a staff note, the ``draft-pending`` label, opening the
conversation) is what tells a person it is waiting.

:class:`ChatwootHandOff` is the core's
:class:`inbox_core.handoff.HandOffActions`: a private note, labels (added to
the conversation's existing ones), an optional assignee, and opening the
conversation.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from inbox_core.chatwoot.api import ChatwootApi, ChatwootError
from inbox_core.chatwoot.meta import REPLY_LIMITS, fits_every_channel, split_reply
from inbox_core.handoff import HandOffRequest
from inbox_core.messages import OutboundReply
from inbox_core.quick_replies import MENU_BODY_LIMIT, MenuOffer

__all__ = ["ChatwootHandOff", "ChatwootReplySink", "conversation_id_of"]

logger = logging.getLogger("inbox_core.chatwoot")

PART_POLLS = 40
"""How many times the sink reads the conversation for one part, waiting for Meta to take it."""
PART_POLL_SECONDS = 0.5


def conversation_id_of(thread_key: str) -> int:
    """Chatwoot's conversation display id, from the core's thread key."""
    if not thread_key.isdigit():
        raise ValueError("a Chatwoot thread key is a conversation display id")
    return int(thread_key)


class ChatwootReplySink:
    """Posts replies into Chatwoot conversations; holds by leaving them in the store."""

    def __init__(self, api: ChatwootApi, *, sleep: Callable[[float], object] = time.sleep) -> None:
        self._api = api
        self._sleep = sleep

    def send_to_public(self, reply: OutboundReply) -> str | None:
        """Post ``reply`` in its conversation, where the visitor sees it.

        Returns the id of the last message posted.
        """
        conversation_id = conversation_id_of(reply.thread_key)
        menu = reply.extension_as(MenuOffer)
        posts: list[tuple[str, tuple[tuple[str, str], ...]]] = [
            (part, ()) for part in self._parts(conversation_id, reply.text)
        ]
        if menu is not None:
            # Buttons travel with the last part; one too long for a button message goes first,
            # and a short prompt carries the buttons after it.
            last = posts[-1][0]
            if len(last) > MENU_BODY_LIMIT:
                posts.append((menu.prompt or "-", menu.items))
            else:
                posts[-1] = (last, menu.items)
        sent: str | None = None
        for number, (part, buttons) in enumerate(posts):
            if number and not self._taken_by_meta(conversation_id, sent):
                self._cut_short(
                    conversation_id, number - 1, len(posts), f"Meta refused part {number}"
                )
                break
            try:
                extra = {"buttons": buttons} if buttons else {}
                sent = self._api.send_message(conversation_id, part, **extra)
            except ChatwootError as exc:
                if number == 0:
                    raise
                self._cut_short(conversation_id, number, len(posts), f"HTTP {exc.status}")
                break
        return sent

    def _taken_by_meta(self, conversation_id: int, message_id: str | None) -> bool:
        """False only when Chatwoot says Meta refused the message; True once Meta took it.

        Also True, to send the next part anyway, when Chatwoot cannot tell
        within :data:`PART_POLLS` reads or a newer message hides this one.
        """
        for poll in range(PART_POLLS):
            if poll:
                self._sleep(PART_POLL_SECONDS)
            try:
                latest = self._api.get_conversation(conversation_id).latest
            except ChatwootError:
                continue
            if latest is None or str(latest.id) != message_id:
                return True
            if latest.status == "failed":
                return False
            if latest.source_id:
                return True
        logger.warning("conversation %s: Meta had not taken part of a reply", conversation_id)
        return True

    def _parts(self, conversation_id: int, text: str) -> list[str]:
        if fits_every_channel(text):
            return [text]
        fits = REPLY_LIMITS.get(self._api.get_conversation(conversation_id).channel)
        return [text] if fits is None else split_reply(text, fits)

    def _cut_short(self, conversation_id: int, sent: int, parts: int, why: str) -> None:
        logger.warning(
            "conversation %s: sent %d of %d parts of a reply (%s)",
            conversation_id,
            sent,
            parts,
            why,
        )
        note = (
            f"inbox-core sent only {sent} of the {parts} parts of a long reply ({why}), "
            "so the visitor's answer is cut short. Reply here with the rest if it is needed."
        )
        try:
            self._api.add_private_note(conversation_id, note)
        except ChatwootError as exc:
            logger.warning("could not note the cut-short reply: %s", exc.status)

    def hold_for_review(self, reply: OutboundReply) -> str | None:
        """Nothing to do: the core's store is the review queue the draft tab reads."""
        conversation_id_of(reply.thread_key)
        return None


ASSIGNS_LABEL = "inbox-core-assigns"
"""Added with the hand-off labels when the service itself assigns (``INBOX_CORE_ASSIGNEE_ID``).

The seed's hand-off rule skips a conversation with this label, so the service's
assignee wins and nobody is notified twice (see ``docs/chatwoot.md``).
"""


class ChatwootHandOff:
    """Notes, labels, opening and assignment, through the bot's token."""

    def __init__(self, api: ChatwootApi, *, assignee_id: int | None = None) -> None:
        self._api = api
        self._assignee = assignee_id

    def add_internal_note(self, request: HandOffRequest) -> None:
        """A private note with the core's fixed-phrase summary."""
        self._api.add_private_note(conversation_id_of(request.thread_key), request.note)

    def add_labels(self, request: HandOffRequest) -> None:
        """Add the request's labels, and :data:`ASSIGNS_LABEL` when this service assigns."""
        labels = request.labels
        if labels and self._assignee is not None and request.purpose != "answered":
            labels = (*labels, ASSIGNS_LABEL)
        if labels:
            self._api.add_labels(conversation_id_of(request.thread_key), labels)

    def assign(self, request: HandOffRequest) -> None:
        """Assign to the configured agent, if one is configured."""
        if self._assignee is not None:
            self._api.assign(conversation_id_of(request.thread_key), self._assignee)

    def open_for_person(self, request: HandOffRequest) -> None:
        """Set the conversation to ``open``."""
        self._api.open_conversation(conversation_id_of(request.thread_key))
