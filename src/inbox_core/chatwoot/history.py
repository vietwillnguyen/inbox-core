"""The conversation so far, read from Chatwoot.

:class:`ChatwootHistory` is the :class:`inbox_core.history.HistoryReader` of
the Chatwoot service. It lists the messages before the one being handled and
keeps what a person on the conversation would call the conversation: what the
sender wrote, what the assistant answered and what a person on the team wrote.
Private notes (staff talking among themselves, and the core's own notes about
sources and hand-offs), activity messages and templates are left out.

It needs its own token, a dedicated agent's (never an administrator's, which the
service does not hold): Chatwoot does not let
a bot's token list messages (``docs/chatwoot.md``, "Reading the conversation so
far"). Chatwoot sends the latest 20 messages before the one asked about, so a
conversation full of notes may show fewer turns than ``history.turns``.
"""

from __future__ import annotations

from collections.abc import Sequence

from inbox_core.chatwoot.api import ChatwootApi, ChatwootError, MessageFacts
from inbox_core.chatwoot.meta import WHATSAPP_CHANNEL
from inbox_core.history import HistoryUnavailable
from inbox_core.messages import HistoryTurn, IncomingMessage, Role

__all__ = ["ChatwootHistory", "turn_of"]

CHANNEL_TYPES_BY_KIND = {"whatsapp": WHATSAPP_CHANNEL}
"""The channel types whose earlier messages are read differently, by channel kind."""

BOT_SENDER = "AgentBot"
"""What Chatwoot calls the sender of a message this service's bot posted."""


def turn_of(message: MessageFacts) -> HistoryTurn | None:
    """The turn a Chatwoot message makes, or None when it is not part of the conversation.

    An outgoing message is the assistant's when the bot posted it and staff's
    when anyone else did, a person in Chatwoot or one typing in Meta's apps
    (``external_echo``). Anything unclear is left out, never guessed.
    """
    if message.private:
        return None
    role: Role
    if message.message_type == "incoming":
        role = "customer"
    elif message.message_type == "outgoing":
        if message.sender_type == BOT_SENDER:
            role = "assistant"
        elif message.sender_type == "User" or message.external_echo:
            role = "staff"
        else:
            return None
    else:
        return None
    return HistoryTurn(role, message.content)


class ChatwootHistory:
    """Reads the earlier messages of a Chatwoot conversation."""

    def __init__(self, api: ChatwootApi) -> None:
        self._api = api

    def earlier(self, message: IncomingMessage) -> Sequence[HistoryTurn]:
        """The messages before ``message``, oldest first, or :class:`HistoryUnavailable`."""
        try:
            before = self._api.messages_before(
                int(message.thread_key),
                int(message.provider_message_id),
                CHANNEL_TYPES_BY_KIND.get(message.channel_kind, ""),
            )
        except (ChatwootError, ValueError) as exc:
            raise HistoryUnavailable(f"could not list messages ({type(exc).__name__})") from None
        turns = (turn_of(found) for found in before)
        return tuple(turn for turn in turns if turn is not None)
