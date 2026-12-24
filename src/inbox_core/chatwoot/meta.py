"""What Meta's channels need from the connection, as Chatwoot v4.20.3 relays them.

Chatwoot does all the talking to Meta for Messenger (``Channel::FacebookPage``)
and Instagram (``Channel::Instagram``): the connection reads what Chatwoot
recorded and posts replies into Chatwoot. Beyond the 24-hour reply window
(see :mod:`inbox_core.chatwoot.service`), three things differ from the website
chat, and this module holds each:

**Words Chatwoot wrote, not the visitor.** When a visitor mentions the
account in an Instagram story, or shares a post or a story in a direct
message, Chatwoot stores the message with text of its own ("<name> mentioned
you in the story: ", "Shared post", "Shared story") and marks it with
``content_attributes.image_type``
(``Messages::Messenger::MessageBuilder#fetch_attachment_links``). That text is
not a question, so :func:`read_message` returns no text for it and counts the
attachment: it goes to a person with the holding message, as a photo does. A
reply to a story keeps the visitor's own words (``ig_story_reply``).

**Messages Meta does not pass on.** An Instagram message of a kind Meta does
not deliver arrives marked ``content_attributes.is_unsupported``, with no text
and no attachment. Read as empty, the empty-message guard would drop it and
the visitor would wait for nothing; :func:`read_message` counts it as one
attachment instead, so a person looks at it in Instagram.

**WhatsApp** (``Channel::Whatsapp``, the Cloud API) adds more
cases. A message Meta cannot render arrives with Chatwoot's own placeholder
as its text ("This message is unavailable.", in the installation's language)
and ``is_unsupported``; a Flow reply arrives with Chatwoot's text ("Submitted
a flow response") and ``whatsapp_flow_response``. Neither is the customer's
words, so on WhatsApp :func:`read_message` returns no text and counts one
thing for a person to look at. A shared location and a contact card carry
an attachment of file type ``location`` or ``contact``; a contact card's text is
only the shared name, so those too leave no text and go to a person.

**Reply length.** Meta refuses a text longer than the channel takes: 1,000
bytes of UTF-8 on Instagram (its messaging API), 2,000 characters on
Messenger and 4,096 characters on WhatsApp (Chatwoot sends a bot's text
unsplit). Chatwoot sends a reply as one message and marks it failed when
Meta refuses it, so the visitor would get nothing.
:func:`split_reply` cuts a longer reply into parts that fit, at a paragraph,
line, sentence or word boundary where it can, and the sink posts them in
order. Chatwoot's Instagram formatting of a reply's Markdown only ever
shortens it (a link becomes its address, ``**bold**`` becomes ``*bold*``).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping

__all__ = [
    "CHATWOOT_WORDS",
    "RELAY_ATTRIBUTE",
    "REPLY_LIMITS",
    "ZALO_CHANNEL",
    "channel_of",
    "fits_every_channel",
    "read_message",
    "split_reply",
]

CHATWOOT_WORDS = frozenset({"story_mention", "ig_story", "ig_post"})
"""``content_attributes.image_type`` values whose text Chatwoot wrote itself."""

WHATSAPP_CHANNEL = "Channel::Whatsapp"
PLACE_OR_PERSON = frozenset({"location", "contact"})
"""``attachments[].file_type`` of a shared location and of a shared contact card."""
INSTAGRAM_BYTES = 1000
MESSENGER_CHARACTERS = 2000
WHATSAPP_CHARACTERS = 4096

Fits = Callable[[str], bool]


def _instagram_fits(text: str) -> bool:
    return len(text.encode("utf-8")) <= INSTAGRAM_BYTES


def _messenger_fits(text: str) -> bool:
    return len(text) <= MESSENGER_CHARACTERS


def _whatsapp_fits(text: str) -> bool:
    return len(text) <= WHATSAPP_CHARACTERS


REPLY_LIMITS: Mapping[str, Fits] = {
    "Channel::Instagram": _instagram_fits,
    "Channel::FacebookPage": _messenger_fits,
    WHATSAPP_CHANNEL: _whatsapp_fits,
}
"""Whether a reply's text fits in one message, by Chatwoot channel type."""


def fits_every_channel(text: str) -> bool:
    """True when ``text`` fits in one message on every channel with a limit."""
    return all(fits(text) for fits in REPLY_LIMITS.values())


RELAY_ATTRIBUTE = "inbox_core_channel"
"""The conversation attribute (``additional_attributes``) a relay sets on conversations it opens."""

ZALO_CHANNEL = "Channel::Api:zalo"
"""The channel type of an API inbox's conversation that the Zalo relay opened.

An API inbox is any program's: only a conversation carrying the relay's mark
is Zalo's, so another API inbox keeps no channel kind and no Zalo mode.
"""


def channel_of(channel_type: str, attributes: Mapping[str, object] | None) -> str:
    """Chatwoot's channel type, or :data:`ZALO_CHANNEL` for a conversation the Zalo relay opened."""
    if channel_type == "Channel::Api" and (attributes or {}).get(RELAY_ATTRIBUTE) == "zalo":
        return ZALO_CHANNEL
    return channel_type


def _shares_a_place_or_person(files: object) -> bool:
    """True when an attachment is a WhatsApp location or contact card.

    Chatwoot gives a contact card the shared name as its text, which is not a
    question to answer.
    """
    return isinstance(files, list) and any(
        isinstance(item, Mapping) and item.get("file_type") in PLACE_OR_PERSON for item in files
    )


def read_message(
    content: object,
    content_attributes: Mapping[str, object],
    attachments: int,
    channel_type: str = "",
    files: object = None,
) -> tuple[str, int]:
    """The visitor's own text and the number of things only a person can look at.

    ``channel_type`` is the conversation's Chatwoot channel type, when known,
    and ``files`` Chatwoot's list of the message's attachments, when it has one.
    """
    text = content if isinstance(content, str) else ""
    if channel_type == WHATSAPP_CHANNEL and (
        content_attributes.get("is_unsupported") is True
        or content_attributes.get("whatsapp_flow_response")
        or _shares_a_place_or_person(files)
    ):
        return "", max(attachments, 1)
    if content_attributes.get("image_type") in CHATWOOT_WORDS:
        return "", max(attachments, 1)
    if content_attributes.get("zalo_media"):
        # The Zalo relay (inbox_core.zalo) marks a photo, file, sticker or voice
        # message and writes a placeholder such as "[Image]" as its text.
        return "", max(attachments, 1)
    if content_attributes.get("is_unsupported") is True and not text.strip():
        return "", max(attachments, 1)
    return text, attachments


# Where a part may end, best first: before a blank line, before a line break,
# after a sentence's last mark, before a space. True: the part ends after the
# match; False: before it (the space it leaves is stripped).
_BOUNDARIES = (
    (re.compile(r"\n\s*\n"), False),
    (re.compile(r"\n"), False),
    (re.compile(r"[.!?…](?=\s)"), True),
    (re.compile(r"\s"), False),
)
# A boundary this far into the room a part has is good enough; nearer the
# start, a worse boundary further on is tried first, so parts stay full.
_GOOD_ENOUGH = 0.5


def _longest_fitting(text: str, fits: Fits) -> int:
    """The most leading characters of ``text`` that fit (at least one)."""
    low, high = 1, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if fits(text[:middle]):
            low = middle
        else:
            high = middle - 1
    # Never part a letter from the accent written after it.
    while 1 < low < len(text) and unicodedata.combining(text[low]):
        low -= 1
    return low


def _cut(text: str, fits: Fits) -> int:
    room = _longest_fitting(text, fits)
    if room >= len(text):
        return room
    # One character more than fits, to see whether a boundary follows the room.
    window = text[: room + 1]
    for boundary, after in _BOUNDARIES:
        ends = [m.end() if after else m.start() for m in boundary.finditer(window)]
        ends = [end for end in ends if room * _GOOD_ENOUGH <= end <= room]
        if ends:
            return ends[-1]
    return room


def split_reply(text: str, fits: Fits) -> list[str]:
    """``text`` in parts that each ``fits``, in order; one part when it already fits."""
    if fits(text):
        return [text]
    parts: list[str] = []
    rest = text.strip()
    while rest:
        if fits(rest):
            parts.append(rest)
            break
        cut = _cut(rest, fits)
        part, rest = rest[:cut].rstrip(), rest[cut:].lstrip()
        if part:
            parts.append(part)
    return parts
