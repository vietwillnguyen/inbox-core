"""The conversation so far, read for the classifier and the answer.

A client that sets ``[history] turns`` has the pipeline read that many earlier
messages of a conversation before it triages one, from the channel the
conversation lives in, through a :class:`HistoryReader`. The turns travel on
:attr:`inbox_core.messages.IncomingMessage.history` to the classifier, which
reports two more signals because of them (:mod:`inbox_core.triage`), and to the
answer generator, which is told not to repeat an earlier reply.

What the history is for, and not for:

- It makes a follow-up understood ("and on Saturday?") and lets the core see
  that an answer did not land. Code decides what happens next, from the
  client's category table; the model only reports signals.
- An earlier reply is context, never a source of facts. Every fact in a reply
  still comes from the knowledge it cites, and every price and payment detail
  is still checked against that knowledge.

Privacy: the turns are read, bounded and passed on in memory. The core never
logs them, stores them or puts them in an audit record; the audit record keeps
only counts (:class:`inbox_core.pipeline.AuditRecord`). Where a deployment
stores message text already, the store keeps it encrypted, as before.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from inbox_core.messages import HistoryTurn, IncomingMessage

__all__ = [
    "HistoryReader",
    "HistoryUnavailable",
    "bound_turns",
    "has_earlier_answer",
]

TRUNCATED = "..."
"""What ends a turn that was cut to the client's ``max_chars``."""


class HistoryUnavailable(RuntimeError):  # noqa: N818 - the established naming of this package
    """The earlier messages could not be read. Carries no message text."""


@runtime_checkable
class HistoryReader(Protocol):
    """Reads the earlier messages of the conversation a message belongs to."""

    def earlier(self, message: IncomingMessage) -> Sequence[HistoryTurn]:
        """The messages before ``message``, oldest first, never ``message`` itself.

        Raises :class:`HistoryUnavailable` rather than return a guess. The
        caller bounds the result, so a reader may return more than it needs.
        """
        ...


def bound_turns(
    turns: Sequence[HistoryTurn], *, limit: int, max_chars: int
) -> tuple[HistoryTurn, ...]:
    """The last ``limit`` non-empty turns, each cut to ``max_chars``, oldest first.

    A cut turn keeps its start and ends with :data:`TRUNCATED`, so its length,
    marker included, is ``max_chars``. A turn with no words (an attachment
    only) is dropped before counting, so it never takes a place from a message
    that says something.
    """
    if limit < 1 or max_chars <= len(TRUNCATED):
        return ()
    kept: list[HistoryTurn] = []
    for turn in turns:
        text = " ".join(turn.text.split())
        if not text:
            continue
        if len(text) > max_chars:
            text = text[: max_chars - len(TRUNCATED)].rstrip() + TRUNCATED
        kept.append(HistoryTurn(turn.role, text))
    return tuple(kept[-limit:])


def has_earlier_answer(history: Sequence[HistoryTurn]) -> bool:
    """Whether the assistant already wrote in this conversation, as far as ``history`` shows.

    Only then can an answer have failed to land, so only then are the
    follow-up signals asked for.
    """
    return any(turn.role == "assistant" for turn in history)
