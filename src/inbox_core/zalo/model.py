"""What a verified Zalo webhook event says, in one shape for both routes."""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = ["MEDIA_KINDS", "InboundEvent", "ZaloError", "ZaloQuotaError"]

MEDIA_KINDS = frozenset({"image", "file", "sticker", "voice", "video", "gif", "location"})
"""Kinds a person looks at: the assistant never reads them, so they go to a person."""


class ZaloError(RuntimeError):
    """A Zalo call failed. Names the operation and Zalo's code, never a body or token."""

    def __init__(self, operation: str, code: int) -> None:
        super().__init__(f"zalo {operation} failed (code {code})")
        self.operation = operation
        self.code = code


class ZaloQuotaError(ZaloError):
    """The Bot Platform refused a send because the bot's monthly message quota is used up."""


@dataclass(frozen=True)
class InboundEvent:
    """One message event from Zalo. ``text`` and the urls are hidden from ``repr``.

    ``kind`` is ``text``, ``link``, ``unsupported`` or one of
    :data:`MEDIA_KINDS`. ``echo`` marks a message the Official Account itself
    sent (``oa_send_*``), typed by a person in the Zalo app or sent through
    the API: ``user_id`` is then the customer it was sent to.
    ``text`` is a text message's words, a caption or a link's address;
    ``media_urls`` are the addresses of any files.
    """

    kind: str
    user_id: str
    message_id: str
    sent_at_ms: int
    display_name: str = field(default="", repr=False)
    text: str = field(default="", repr=False)
    media_urls: tuple[str, ...] = field(default=(), repr=False)
    echo: bool = False
    oa_id: str = ""
