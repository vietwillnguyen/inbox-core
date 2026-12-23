"""The email-specific part of a message and of a reply.

Kept out of the core shape because nothing in the core reads it: RFC 5322
threading ids, the headers the email guards inspect and Gmail's label ids
matter only to email code.

**Machine mail.** Mail no person wrote for this inbox (a notification, a
newsletter, a receipt, an out-of-office reply) needs neither an answer nor a
person. Two guards drop it before any model sees it, by the signals mail
software itself sets, as help desks and mail providers sort it:
:class:`AutoSubmittedGuard` for RFC 3834's ``Auto-Submitted``, and
:class:`AutomatedSenderGuard` for bulk and list mail (``List-Unsubscribe``,
RFC 2369; ``Precedence: bulk``, ``list`` or ``junk``) and for a sender whose
address says replies go nowhere (``no-reply@``, ``notifications-noreply@``,
``mailer-daemon@``). :data:`MACHINE_MAIL_GUARDS` names both, so a channel can
tell machine mail from a message dropped for another reason.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from inbox_core.guards import GuardVerdict
from inbox_core.messages import ChannelExtension, IncomingMessage

__all__ = [
    "MACHINE_MAIL_GUARDS",
    "AutoSubmittedGuard",
    "AutomatedSenderGuard",
    "EmailDetails",
    "EmailReplyDetails",
    "is_no_reply_address",
]

BULK_PRECEDENCE = frozenset({"bulk", "list", "junk"})
"""``Precedence`` values that mark mail sent to many at once (RFC 2076, RFC 3834 section 2)."""

# A local part that says replies go nowhere: "noreply", "no-reply",
# "do_not_reply", "donotreply", alone or as one hyphenated, dotted or
# underscored part of it ("notifications-noreply", "noreply-dmarc-support").
_NO_REPLY = re.compile(r"(?:^|[._+-])(?:no|do[._-]?not)[._-]?reply(?:$|[._+-])")
_DAEMONS = frozenset({"mailer-daemon"})


@dataclass(frozen=True)
class EmailDetails(ChannelExtension):
    """Email facts about one inbound message.

    ``headers`` holds the headers email guards read, by lower-case name.
    They are hidden from ``repr`` because ``From`` and ``Subject`` are
    among them. ``from`` holds the sender's addresses, comma-separated.
    ``in_reply_to`` and ``references`` are the threading headers: either
    one set means the sender is answering an earlier email, not writing first.
    """

    rfc_message_id: str
    references: tuple[str, ...] = ()
    in_reply_to: tuple[str, ...] = ()
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    label_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class EmailReplyDetails(ChannelExtension):
    """Email facts a reply needs to thread correctly."""

    subject: str = field(default="", repr=False)
    references: tuple[str, ...] = ()


class AutoSubmittedGuard:
    """Drops an automatic email, such as an out-of-office reply.

    RFC 3834 marks one with an ``Auto-Submitted`` header other than ``no``.
    Answering one would only start a loop between two machines, and it asks nothing of a person.
    A message with no :class:`EmailDetails` is not an email and passes.
    """

    name = "email_auto_submitted"

    def check(self, message: IncomingMessage) -> GuardVerdict | None:
        """``drop`` for an automatic email."""
        details = message.extension_as(EmailDetails)
        if details is None:
            return None
        if details.headers.get("auto-submitted", "no") != "no":
            return GuardVerdict("drop", "auto-submitted message")
        return None


def is_no_reply_address(address: str) -> bool:
    """Whether ``address``'s local part says replies to it go nowhere."""
    local, at, _ = address.strip().strip("<>").lower().rpartition("@")
    if not at:
        return False
    return local in _DAEMONS or _NO_REPLY.search(local) is not None


class AutomatedSenderGuard:
    """Drops bulk mail and mail from an address that takes no replies.

    ``List-Unsubscribe`` (RFC 2369) is on mailing-list and marketing mail;
    ``Precedence: bulk``, ``list`` or ``junk`` marks mail sent to many at once;
    a ``from`` address such as ``no-reply@`` or ``notifications-noreply@``
    says nobody reads a reply. Such mail asks nothing of a person, and an
    answer would reach nobody. A sender with several addresses is a no-reply
    one only if every address is. A message with no :class:`EmailDetails` is
    not an email and passes.
    """

    name = "email_automated_sender"

    def check(self, message: IncomingMessage) -> GuardVerdict | None:
        """``drop`` for bulk or list mail, or mail from a no-reply address."""
        details = message.extension_as(EmailDetails)
        if details is None:
            return None
        headers = details.headers
        if headers.get("list-unsubscribe", "").strip():
            return GuardVerdict("drop", "bulk mail (List-Unsubscribe)")
        if headers.get("precedence", "").strip().lower() in BULK_PRECEDENCE:
            return GuardVerdict("drop", "bulk mail (Precedence)")
        senders = [a for a in headers.get("from", "").split(",") if a.strip()]
        if senders and all(is_no_reply_address(a) for a in senders):
            return GuardVerdict("drop", "no-reply sender")
        return None


MACHINE_MAIL_GUARDS = frozenset({AutoSubmittedGuard.name, AutomatedSenderGuard.name})
"""The guards whose ``drop`` means the email was machine mail."""
