"""The Zalo Bot Platform (bot.zaloplatforms.com): receive events, send text.

A client creates a bot in the Zalo app and gives the relay its token. The
relay registers its webhook with ``setWebhook`` and a secret; Zalo sends that
secret back in ``X-Bot-Api-Secret-Token`` on every event.

Errors name the operation and Zalo's error code, never a response body. A
used-up monthly quota is error 429, raised as
:class:`~inbox_core.zalo.model.ZaloQuotaError` so the relay hands the
conversation to a person.
"""

from __future__ import annotations

import hmac
from collections.abc import Mapping
from typing import Any

import httpx

from inbox_core.zalo.model import InboundEvent, ZaloError, ZaloQuotaError

__all__ = ["BotClient", "parse_event", "secret_matches"]

API_BASE = "https://bot-api.zaloplatforms.com"
SECRET_HEADER = "X-Bot-Api-Secret-Token"  # noqa: S105 - a header name, not a secret
_MEDIA = {
    "message.image.received": "image",
    "message.sticker.received": "sticker",
    "message.voice.received": "voice",
    "message.file.received": "file",
}
_MEDIA_URL = {
    "image": "photo_url",
    "sticker": "sticker_url",
    "voice": "voice_url",
    "file": "file_url",
}


def secret_matches(received: str | None, expected: str) -> bool:
    """True when the webhook's secret header equals this bot's secret, in constant time."""
    return (
        bool(received)
        and bool(expected)
        and hmac.compare_digest((received or "").encode(), expected.encode())
    )


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _str(value: object) -> str:
    return value if isinstance(value, str) else ""


def parse_event(body: Mapping[str, Any]) -> InboundEvent | None:
    """A message event from a verified webhook body, or None for anything not to relay.

    None covers an event that is not a message, a message from a bot, and a
    group chat: the relay answers one-to-one chats only.
    """
    name = _str(body.get("event_name"))
    message = _mapping(body.get("message"))
    sender, chat = _mapping(message.get("from")), _mapping(message.get("chat"))
    user_id, message_id = _str(chat.get("id")), _str(message.get("message_id"))
    if not name.startswith("message.") or not user_id or not message_id:
        return None
    if chat.get("chat_type") != "PRIVATE" or sender.get("is_bot") is True:
        return None
    date = message.get("date")
    common: dict[str, Any] = {
        "user_id": user_id,
        "message_id": message_id,
        "sent_at_ms": date if isinstance(date, int) and not isinstance(date, bool) else 0,
        "display_name": _str(sender.get("display_name")),
    }
    if name == "message.text.received":
        return InboundEvent(kind="text", text=_str(message.get("text")), **common)
    if name == "message.link.received":
        caption, link = _str(message.get("caption")), _str(message.get("link_url"))
        return InboundEvent(kind="link", text=" ".join(p for p in (caption, link) if p), **common)
    kind = _MEDIA.get(name)
    if kind is None:
        return InboundEvent(kind="unsupported", **common)
    url = _str(message.get(_MEDIA_URL[kind]))
    return InboundEvent(
        kind=kind,
        text=_str(message.get("caption")),
        media_urls=(url,) if url else (),
        **common,
    )


class BotClient:
    """One bot's API: ``getMe``, ``setWebhook`` and ``sendMessage``."""

    def __init__(self, token: str, http: httpx.Client, *, base: str = API_BASE) -> None:
        self._token = token
        self._http = http
        self._base = base

    def __repr__(self) -> str:
        return "BotClient()"

    def _call(self, method: str, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        try:
            response = self._http.post(
                f"{self._base}/bot{self._token}/{method}", json=dict(payload), timeout=15
            )
        except httpx.HTTPError:
            # The URL holds the token; the exception text must not travel.
            raise ZaloError(method, 0) from None
        try:
            body = response.json()
        except ValueError:
            body = {}
        data = _mapping(body)
        code = data.get("error_code")
        if not isinstance(code, int) or isinstance(code, bool):
            code = 0 if response.is_success and data.get("ok") is True else response.status_code
        if code == 429 or response.status_code == 429:
            raise ZaloQuotaError(method, 429)
        if code != 0 or data.get("ok") is not True:
            raise ZaloError(method, code or response.status_code)
        return _mapping(data.get("result"))

    def get_me(self) -> Mapping[str, Any]:
        """The bot's identity; raises :class:`ZaloError` when the token is not valid."""
        return self._call("getMe", {})

    def set_webhook(self, url: str, secret_token: str) -> None:
        """Point the bot's events at ``url``, signed with ``secret_token`` (8 to 256 characters)."""
        self._call("setWebhook", {"url": url, "secret_token": secret_token})

    def send_text(self, chat_id: str, text: str) -> str:
        """Send one message of 1 to 2,000 characters; returns Zalo's message id."""
        result = self._call("sendMessage", {"chat_id": chat_id, "text": text})
        return _str(result.get("message_id"))
