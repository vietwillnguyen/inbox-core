"""Reading a conversation's people's own words, for suggestions learned from their replies.

:class:`ChatwootEvidence` is the :class:`inbox_core.suggestions.writer.EvidenceReader` of the
Chatwoot service. It needs the history token (a dedicated agent's, never the bot's or an
administrator's): Chatwoot does not let a bot's token list messages
(:mod:`inbox_core.chatwoot.history`). It returns what the people on the team wrote after a
message, and the names to keep out of the entry: the visitor's and every agent's in the
messages it read. Chatwoot lists the latest 20 messages before the one asked about, so a person's
reply buried under more than 20 later messages is not read.
"""

from __future__ import annotations

from inbox_core.chatwoot.api import ChatwootApi, ChatwootError
from inbox_core.chatwoot.history import turn_of
from inbox_core.suggestions.writer import EvidenceUnavailable, PersonWords

__all__ = ["ChatwootEvidence"]


class ChatwootEvidence:
    """Staff messages of a Chatwoot conversation, read through the history token."""

    def __init__(self, api: ChatwootApi) -> None:
        self._api = api

    def person_words(self, thread_key: str, *, after_message: str | None) -> PersonWords:
        """Staff messages after message ``after_message`` (a Chatwoot message id), oldest first."""
        try:
            conversation_id = int(thread_key)
            after = int(after_message) if after_message else 0
            facts = self._api.get_conversation(conversation_id)
            latest = facts.latest
            listed = (
                self._api.messages_before(conversation_id, latest.id + 1)
                if latest is not None
                else ()
            )
        except (ChatwootError, ValueError) as exc:
            raise EvidenceUnavailable(
                f"could not read the conversation ({type(exc).__name__})"
            ) from None
        replies: list[str] = []
        names = [facts.contact_name]
        for message in listed:
            turn = turn_of(message)
            if turn is None or turn.role != "staff":
                continue
            names.append(message.sender_name)
            if message.id > after and turn.text.strip():
                replies.append(turn.text.strip())
        return PersonWords(tuple(replies), tuple(name for name in names if name.strip()))
