"""The Zalo Official Account API v3 and its OAuth v4 sign-in with PKCE.

Webhook: Zalo signs each event with ``X-ZEvent-Signature``, the SHA-256 of the
app id, the raw body, the event's timestamp and the app's OA secret key, in
that order. The relay answers within two seconds, so it verifies and queues
(:mod:`inbox_core.zalo.relay`) and sends nothing from the request.

Sign-in: the OA administrator approves the app on Zalo's page, which sends
the browser back with a code. The code and a PKCE verifier become an access
token and a refresh token. A refresh token is single use, so every refresh
returns a new pair, and the caller must store that pair before using it
(:meth:`inbox_core.zalo.store.ZaloStore.replace_oa_tokens`).

Errors name the operation and Zalo's error code, never a body or a token.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx

from inbox_core.zalo.model import InboundEvent, ZaloError

__all__ = [
    "OAuthClient",
    "OaClient",
    "TokenPair",
    "authorize_url",
    "challenge_for",
    "new_pkce",
    "parse_event",
    "signature_matches",
]

OPEN_API = "https://openapi.zalo.me"
OAUTH = "https://oauth.zaloapp.com"
REPLY_WINDOW_HOURS = 168
"""How long after a customer's last message the API still takes a reply: seven days."""
INVALID_TOKEN_CODES = frozenset({-216, -124})
"""Zalo's error codes for an access token that is expired or not valid."""
_MEDIA = {
    "user_send_image": "image",
    "user_send_file": "file",
    "user_send_sticker": "sticker",
    "user_send_audio": "voice",
    "user_send_video": "video",
    "user_send_gif": "gif",
    "user_send_location": "location",
}


def signature_for(app_id: str, raw_body: bytes, timestamp: str, oa_secret: str) -> str:
    """The ``X-ZEvent-Signature`` value for an event."""
    material = app_id.encode() + raw_body + timestamp.encode() + oa_secret.encode()
    return hashlib.sha256(material).hexdigest()


def signature_matches(
    header: str | None, *, app_id: str, raw_body: bytes, timestamp: str, oa_secret: str
) -> bool:
    """True when ``header`` is this body's signature (a leading ``mac=`` is allowed)."""
    if not header or not oa_secret or not app_id:
        return False
    received = header.strip().removeprefix("mac=").lower()
    expected = signature_for(app_id, raw_body, timestamp, oa_secret)
    return hmac.compare_digest(received.encode(), expected.encode())


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _urls(message: Mapping[str, Any]) -> tuple[str, ...]:
    found: list[str] = []
    attachments = message.get("attachments")
    for item in attachments if isinstance(attachments, list) else []:
        url = _str(_mapping(_mapping(item).get("payload")).get("url"))
        if url:
            found.append(url)
    return tuple(found)


def parse_event(body: Mapping[str, Any]) -> InboundEvent | None:
    """A message event from a verified webhook body, or None for anything not to relay.

    ``user_send_*`` events are customers' messages. ``oa_send_*`` events are
    echoes of what the Official Account sent: they carry the customer in
    ``recipient`` and are marked ``echo``.
    """
    name = _str(body.get("event_name"))
    message = _mapping(body.get("message"))
    sender, recipient = _mapping(body.get("sender")), _mapping(body.get("recipient"))
    echo = name.startswith("oa_send_")
    if not echo and not name.startswith("user_send_"):
        return None
    user_id = _str(recipient.get("id") if echo else sender.get("id"))
    oa_id = _str(sender.get("id") if echo else recipient.get("id"))
    message_id = _str(message.get("msg_id"))
    stamp = _str(body.get("timestamp"))
    if not user_id or not message_id:
        return None
    common: dict[str, Any] = {
        "user_id": user_id,
        "message_id": message_id,
        "sent_at_ms": int(stamp) if stamp.isdigit() else 0,
        "echo": echo,
        "oa_id": oa_id,
    }
    kind = name.split("_", 2)[2] if name.count("_") >= 2 else ""
    text = _str(message.get("text"))
    if kind == "text":
        return InboundEvent(kind="text", text=text, **common)
    if kind == "link":
        return InboundEvent(kind="link", text=text, media_urls=_urls(message), **common)
    if echo:
        media = kind if kind in {"image", "file", "sticker", "gif", "video"} else "unsupported"
    else:
        media = _MEDIA.get(name, "unsupported")
    return InboundEvent(kind=media, text=text, media_urls=_urls(message), **common)


def challenge_for(verifier: str) -> str:
    """The PKCE S256 challenge of a verifier: unpadded base64url of its SHA-256 (RFC 7636)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def new_pkce() -> tuple[str, str]:
    """A PKCE ``(verifier, challenge)`` pair."""
    verifier = secrets.token_urlsafe(48)
    return verifier, challenge_for(verifier)


def authorize_url(app_id: str, redirect_uri: str, challenge: str, state: str) -> str:
    """The page where the account's administrator approves the app."""
    query = urlencode(
        {
            "app_id": app_id,
            "redirect_uri": redirect_uri,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
        }
    )
    return f"{OAUTH}/v4/oa/permission?{query}"


@dataclass(frozen=True)
class TokenPair:
    """An access token and its single-use refresh token. Hidden from ``repr``."""

    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_in: int


class OAuthClient:
    """Trades an authorisation code or a refresh token for a new token pair."""

    def __init__(
        self, app_id: str, app_secret: str, http: httpx.Client, *, base: str = OAUTH
    ) -> None:
        self._app_id = app_id
        self._secret = app_secret
        self._http = http
        self._base = base

    def __repr__(self) -> str:
        return "OAuthClient()"

    def _token(self, operation: str, form: Mapping[str, str]) -> TokenPair:
        try:
            response = self._http.post(
                f"{self._base}/v4/oa/access_token",
                data={**form, "app_id": self._app_id},
                headers={"secret_key": self._secret},
                timeout=15,
            )
            body = _mapping(response.json())
        except (httpx.HTTPError, ValueError):
            raise ZaloError(operation, 0) from None
        access, refresh = _str(body.get("access_token")), _str(body.get("refresh_token"))
        if not access or not refresh:
            code = body.get("error")
            raise ZaloError(operation, code if isinstance(code, int) else response.status_code)
        expires = _str(body.get("expires_in")) or str(body.get("expires_in", ""))
        return TokenPair(access, refresh, int(expires) if expires.isdigit() else 3600)

    def exchange(self, code: str, verifier: str) -> TokenPair:
        """The first pair for an approved code."""
        return self._token(
            "oauth exchange",
            {"code": code, "grant_type": "authorization_code", "code_verifier": verifier},
        )

    def refresh(self, refresh_token: str) -> TokenPair:
        """A new pair; ``refresh_token`` can never be used again."""
        return self._token(
            "oauth refresh", {"refresh_token": refresh_token, "grant_type": "refresh_token"}
        )


class OaClient:
    """Sends a customer-service text from one Official Account."""

    def __init__(self, access_token: str, http: httpx.Client, *, base: str = OPEN_API) -> None:
        self._token = access_token
        self._http = http
        self._base = base

    def __repr__(self) -> str:
        return "OaClient()"

    def account_id(self) -> str:
        """The id of the Official Account this token belongs to, as Zalo says it."""
        try:
            response = self._http.get(
                f"{self._base}/v2.0/oa/getoa", headers={"access_token": self._token}, timeout=15
            )
            body = _mapping(response.json())
        except (httpx.HTTPError, ValueError):
            raise ZaloError("oa profile", 0) from None
        found = _mapping(body.get("data")).get("oa_id")
        if body.get("error") != 0 or not found:
            code = body.get("error")
            raise ZaloError("oa profile", code if isinstance(code, int) else response.status_code)
        return str(found)

    def send_text(self, user_id: str, text: str) -> str:
        """Send one message of 1 to 2,000 characters; returns Zalo's message id."""
        operation = "oa send"
        try:
            response = self._http.post(
                f"{self._base}/v3.0/oa/message/cs",
                json={"recipient": {"user_id": user_id}, "message": {"text": text}},
                headers={"access_token": self._token},
                timeout=15,
            )
            body = _mapping(response.json())
        except (httpx.HTTPError, ValueError):
            raise ZaloError(operation, 0) from None
        code = body.get("error")
        if code != 0:
            raise ZaloError(operation, code if isinstance(code, int) else response.status_code)
        return str(_mapping(body.get("data")).get("message_id", ""))
