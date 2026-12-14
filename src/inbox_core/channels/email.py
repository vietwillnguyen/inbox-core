"""The email-specific part of a message and of a reply.

Kept out of the core shape because nothing in the core reads it: RFC 5322
threading ids, the headers the email guards inspect and Gmail's label ids
matter only to email code.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from inbox_core.guards import GuardVerdict
from inbox_core.messages import ChannelExtension, IncomingMessage

__all__ = ["AutoSubmittedGuard", "EmailDetails", "EmailReplyDetails"]


@dataclass(frozen=True)
class EmailDetails(ChannelExtension):
    """Email facts about one inbound message.

    ``headers`` holds the headers email guards read, by lower-case name.
    They are hidden from ``repr`` because ``From`` and ``Subject`` are
    among them.
    """

    rfc_message_id: str
    references: tuple[str, ...] = ()
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    label_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class EmailReplyDetails(ChannelExtension):
    """Email facts a reply needs to thread correctly."""

    subject: str = field(default="", repr=False)
    references: tuple[str, ...] = ()


class AutoSubmittedGuard:
    """Drops an automatic email, such as an out-of-office reply.

    RFC 3834 marks one with an ``Auto-Submitted`` header other than ``no``;
    some mail systems send ``X-Autoreply: yes`` instead. Answering one would
    only start a loop between two machines, and it asks nothing of a person.
    A message with no :class:`EmailDetails` is not an email and passes.
    """

    name = "email_auto_submitted"

    def check(self, message: IncomingMessage) -> GuardVerdict | None:
        """``drop`` for an automatic email."""
        details = message.extension_as(EmailDetails)
        if details is None:
            return None
        headers = details.headers
        if headers.get("auto-submitted", "no").strip().lower() != "no":
            return GuardVerdict("drop", "auto-submitted message")
        if headers.get("x-autoreply", "").strip().lower() == "yes":
            return GuardVerdict("drop", "auto-submitted message")
        return None
