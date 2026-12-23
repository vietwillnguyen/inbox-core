"""What Chatwoot's email channel needs from the connection, as Chatwoot v4.20.3 records it.

Chatwoot reads the mailbox (an email inbox, ``Channel::Email``, polling it
over IMAP or receiving forwarded mail) and records each email as an incoming
message; the agent bot answers it like a chat, and Chatwoot emails the bot's
reply in the thread. Four things differ from the website chat:

**The visitor's own words.** ``content`` is the whole email, the quoted
thread under the visitor's reply included (``MailboxHelper#mail_content``).
Chatwoot keeps the reply with the quoted part trimmed off in
``content_attributes.email.text_content.quoted`` (or ``html_content.quoted``
for a mail with no text part), and computes ``processed_message_content``
from them the same way (``Message#ensure_processed_message_content``).
Read as the visitor's, the quoted thread would put the assistant's own
earlier answers, prices included, in front of the classifier.
:func:`read_email` returns the trimmed text, by Chatwoot's own rule.

**Machine mail.** Chatwoot flags an email with an ``Auto-Submitted``
header other than ``no``, or ``X-Autoreply: yes``, as ``auto_reply``, and
still passes it to the agent bot (``MailPresenter#auto_reply?``).
:func:`read_email` puts that flag in :class:`EmailDetails` as RFC 3834's
``Auto-Submitted: auto-replied``, where
:class:`inbox_core.channels.email.AutoSubmittedGuard` drops it: an answer to an
out-of-office message would only start a loop between two machines.
It also records the sender, as ``from``: Chatwoot keeps the address a reply
would go to (``Reply-To``, else ``From``), lower-cased
(``MailPresenter#from``), where
:class:`inbox_core.channels.email.AutomatedSenderGuard` drops mail from a
``no-reply`` address. That guard reads ``List-Unsubscribe`` and
``Precedence`` too, but Chatwoot v4.20.3 keeps no other header of the mail
than ``X-Original-From``, ``X-Original-Sender`` and ``X-Forwarded-For``
(``MailPresenter#headers_data``): :func:`read_email` copies the two from
``content_attributes.email.headers`` should a later Chatwoot keep them, and
until then bulk mail from an ordinary address is left to triage's own
category for it.

**The subject.** An email's question may be only in its subject, with an
empty body. :func:`read_email` returns it, and the core reads it with the
text.

**Liquid.** Chatwoot renders Liquid in every outgoing message it creates,
public reply or private note, on every channel (``Liquidable``), and again in
an email's body (``Messages::MessageBuilder#process_liquid_in_email_body``),
with the contact, conversation and account as variables. ``{{ ... }}`` in an
answer would be replaced and ``{% ... %}`` would run, so the visitor would get
something other than what was approved. :func:`escape_liquid` makes Chatwoot
render the text back to exactly itself.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from inbox_core.channels.email import EmailDetails

__all__ = ["AUTO_REPLIED", "LIST_HEADERS", "EmailMessage", "escape_liquid", "read_email"]

AUTO_REPLIED = {"auto-submitted": "auto-replied"}
"""The header :func:`read_email` records for a message Chatwoot flags as ``auto_reply``."""
LIST_HEADERS = ("list-unsubscribe", "precedence")
"""Headers :func:`read_email` copies from Chatwoot's ``headers``, should it keep them."""

# Liquidable#modified_liquid_content wraps each `code` span in {% raw %}, so
# Chatwoot never renders inside one: the same spans are left as they are.
_CODE = re.compile(r"`(.*?)`", re.DOTALL)
# Liquid opens a tag with "{{" or "{%"; a "{" that starts one is written as an
# output tag of its own that prints "{". A "{" just before a code span starts
# one too, with the "{% raw %}" Chatwoot puts there.
_OPENS = re.compile(r"\{(?=[{%])")
_OPENS_BEFORE_CODE = re.compile(r"\{(?=[{%]|\Z)")
_BRACE = '{{ "{" }}'


@dataclass(frozen=True)
class EmailMessage:
    """What the connection reads of one email.

    ``text`` is the visitor's own words with the quoted thread trimmed off,
    or None when Chatwoot kept no trimmed part, in which case Chatwoot itself
    uses ``content``. ``text`` and ``subject`` are hidden from ``repr``.
    """

    text: str | None = field(repr=False)
    subject: str = field(repr=False)
    details: EmailDetails


def _strings(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list | tuple):
        return tuple(item for item in value if isinstance(item, str))
    return ()


def _quoted(part: object) -> str | None:
    if not isinstance(part, Mapping):
        return None
    quoted = part.get("quoted")
    return quoted if isinstance(quoted, str) else None


def read_email(content_attributes: Mapping[str, object]) -> EmailMessage | None:
    """The email in a message's ``content_attributes``, or None for a message that is not one."""
    email = content_attributes.get("email")
    if not isinstance(email, Mapping):
        return None
    # Chatwoot's order: the text part's trimmed reply, then the HTML part's.
    # An empty trimmed reply is kept: the visitor wrote nothing new.
    text = _quoted(email.get("text_content"))
    if text is None:
        text = _quoted(email.get("html_content"))
    subject = email.get("subject")
    message_id = email.get("message_id")
    return EmailMessage(
        text=text,
        subject=subject if isinstance(subject, str) else "",
        details=EmailDetails(
            rfc_message_id=message_id if isinstance(message_id, str) else "",
            references=_strings(email.get("references")),
            in_reply_to=_strings(email.get("in_reply_to")),
            headers=_headers(email),
        ),
    )


def _headers(email: Mapping[str, object]) -> dict[str, str]:
    """The headers the email guards read, by lower-case name."""
    headers: dict[str, str] = {}
    if email.get("auto_reply") is True:
        headers.update(AUTO_REPLIED)
    senders = ", ".join(a.strip() for a in _strings(email.get("from")) if a.strip())
    if senders:
        headers["from"] = senders
    kept = email.get("headers")
    if isinstance(kept, Mapping):
        for name, value in kept.items():
            if isinstance(name, str) and isinstance(value, str) and name.lower() in LIST_HEADERS:
                headers[name.lower()] = value
    return headers


def escape_liquid(text: str) -> str:
    """``text`` written so that Chatwoot's Liquid rendering gives back exactly ``text``."""
    parts: list[str] = []
    start = 0
    for code in _CODE.finditer(text):
        parts.append(_OPENS_BEFORE_CODE.sub(_BRACE, text[start : code.start()]))
        parts.append(code.group(0))
        start = code.end()
    parts.append(_OPENS.sub(_BRACE, text[start:]))
    return "".join(parts)
