"""The relay: Zalo events into a client's Chatwoot API inbox, and replies back out.

Inbound: a webhook handler (:mod:`inbox_core.zalo.app`) verifies the request
and :meth:`Relay.accept` queues the event; :meth:`Relay.work_once` relays one
queued event into Chatwoot. Outbound: Chatwoot's inbox webhook reaches
:meth:`Relay.send_reply`, which sends a person's or the assistant's reply to
Zalo in parts of at most 2,000 characters.

Failing closed: a reply Zalo refuses leaves a private note for staff and is
never retried silently; a bot whose monthly quota is used up hands the
conversation to a person. Only identifiers, kinds, codes and counts are logged.
"""

from __future__ import annotations

import logging
import re
import secrets
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from urllib.parse import urlsplit

import httpx

from inbox_core.handoff import HANDOFF_LABEL
from inbox_core.zalo import bot, oa
from inbox_core.zalo.chatwoot import RELAY_MARK, ChatwootInbox, ChatwootInboxError
from inbox_core.zalo.model import MEDIA_KINDS, InboundEvent, ZaloError, ZaloQuotaError
from inbox_core.zalo.store import Client, Thread, ZaloStore
from inbox_core.zalo.text import reply_parts

__all__ = ["OaApp", "Relay", "RelayError", "valid_name"]

logger = logging.getLogger("inbox_core.zalo")

NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
MAX_MEDIA_BYTES = 10 * 1024 * 1024
DEFAULT_MEDIA_HOSTS = ("zdn.vn", "zadn.vn", "zalo.me", "zaloapp.com")
"""Host suffixes the relay will download a customer's file from: Zalo's own."""
REFRESH_BEFORE = timedelta(minutes=5)
REFRESH_AHEAD = timedelta(hours=1)
"""How long before an access token ends the worker refreshes it, so a quiet account's
refresh token, good for about three months, is renewed too."""
ECHO_DELAY = timedelta(seconds=5)
"""How long an ``oa_send`` echo waits in the queue, so the id of a reply the relay sent
is stored before the echo is read and the reply is not written into Chatwoot twice."""
_PLACEHOLDERS = {
    "image": "[Image]",
    "file": "[File]",
    "sticker": "[Sticker]",
    "voice": "[Voice message]",
    "video": "[Video]",
    "gif": "[GIF]",
    "location": "[Location]",
    "unsupported": "[A message Zalo does not pass on]",
}


class RelayError(ValueError):
    """A request to the relay cannot be done. The message is safe to show to its administrator."""


def valid_name(name: str) -> bool:
    """True for a client name: lower-case letters, digits and hyphens."""
    return bool(NAME.match(name))


class OaApp:
    """The one Zalo app every Official Account client approves. Secrets hidden from ``repr``."""

    def __init__(self, app_id: str, app_secret: str, oa_secret: str) -> None:
        self.app_id = app_id
        self.app_secret = app_secret
        self.oa_secret = oa_secret

    def __repr__(self) -> str:
        return f"OaApp(app_id={self.app_id!r})"


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class Relay:
    """Zalo to Chatwoot and back, for every client in the store."""

    def __init__(
        self,
        store: ZaloStore,
        *,
        chatwoot_url: str,
        public_origin: str,
        http: httpx.Client,
        hook_origin: str | None = None,
        oa_app: OaApp | None = None,
        media_hosts: Sequence[str] = DEFAULT_MEDIA_HOSTS,
        bot_base: str = bot.API_BASE,
        oa_base: str = oa.OPEN_API,
        oauth_base: str = oa.OAUTH,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._chatwoot_url = chatwoot_url
        self._origin = public_origin.rstrip("/")
        # Chatwoot posts the inbox webhook here; on a host where it shares a network with the
        # relay that is an internal address, so the hook need not be public.
        self._hook_origin = (hook_origin or public_origin).rstrip("/")
        self._http = http
        self._oa_app = oa_app
        self._media_hosts = tuple(media_hosts)
        self._bot_base, self._oa_base, self._oauth_base = bot_base, oa_base, oauth_base
        self._clock = clock
        self.store = store
        self._token_lock = threading.Lock()

    # -- addresses ---------------------------------------------------------

    def bot_webhook_url(self, name: str) -> str:
        """Where Zalo's Bot Platform sends a client's events."""
        return f"{self._origin}/zalo/bot/{name}"

    def oa_callback_url(self) -> str:
        """Where an Official Account's administrator comes back after approving the app."""
        return f"{self._origin}/zalo/oa/callback"

    def _chatwoot_hook_url(self, name: str, hook_token: str) -> str:
        return f"{self._hook_origin}/zalo/chatwoot/{name}/{hook_token}"

    def _chatwoot(self, client: Client) -> ChatwootInbox:
        return ChatwootInbox(
            self._chatwoot_url, client.account_id, client.chatwoot_token, self._http
        )

    # -- joining at run time ----------------------------------------------

    def add_bot_client(
        self,
        name: str,
        *,
        account_id: int,
        chatwoot_token: str,
        bot_token: str,
        agent_bot_id: int | None = None,
    ) -> None:
        """Add a client by its Zalo Bot token: no rebuild, no restart.

        Checks the token with ``getMe``, makes the Chatwoot inbox, then points
        the bot's webhook at the relay with a fresh secret.
        """
        self._need_new_name(name)
        bot_client = bot.BotClient(bot_token, self._http, base=self._bot_base)
        try:
            bot_client.get_me()
        except ZaloError:
            raise RelayError("Zalo did not accept that bot token") from None
        hook_token, secret = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        inbox_id = self._make_inbox(
            name, account_id, chatwoot_token, hook_token, agent_bot_id, reply_window_hours=None
        )
        self.store.add_client(
            name,
            "bot",
            account_id=account_id,
            chatwoot_token=chatwoot_token,
            hook_token=hook_token,
            bot_token=bot_token,
            bot_secret=secret,
        )
        self.store.set_inbox(name, inbox_id)
        try:
            bot_client.set_webhook(self.bot_webhook_url(name), secret)
        except ZaloError as exc:
            self.store.set_status(name, "needs_webhook")
            raise RelayError(f"Zalo refused the webhook (code {exc.code})") from None

    def start_oa_client(
        self,
        name: str,
        *,
        account_id: int,
        chatwoot_token: str,
        agent_bot_id: int | None = None,
    ) -> str:
        """Add a client whose Official Account is not approved yet; returns the approval page."""
        if self._oa_app is None:
            raise RelayError("the Official Account app is not configured")
        self._need_new_name(name)
        hook_token = secrets.token_urlsafe(32)
        inbox_id = self._make_inbox(
            name,
            account_id,
            chatwoot_token,
            hook_token,
            agent_bot_id,
            reply_window_hours=oa.REPLY_WINDOW_HOURS,
        )
        self.store.add_client(
            name,
            "oa",
            account_id=account_id,
            chatwoot_token=chatwoot_token,
            hook_token=hook_token,
            status="needs_oa",
        )
        self.store.set_inbox(name, inbox_id)
        return self.oa_authorize_url(name)

    def oa_authorize_url(self, name: str) -> str:
        """A fresh approval page for a client; each is good for 30 minutes and one use."""
        client = self.store.get_client(name)
        if self._oa_app is None or client is None or client.route != "oa":
            raise RelayError("no such Official Account client")
        verifier, challenge = oa.new_pkce()
        state = secrets.token_urlsafe(24)
        self.store.begin_oauth(name, state, verifier)
        return oa.authorize_url(self._oa_app.app_id, self.oa_callback_url(), challenge, state)

    def finish_oa(self, code: str, state: str) -> str:
        """Complete an administrator's approval; returns the client's name.

        The account's id is read from Zalo with the new token: the address
        the administrator's browser came back to is theirs to edit.
        """
        if self._oa_app is None:
            raise RelayError("the Official Account app is not configured")
        found = self.store.finish_oauth(state)
        if found is None or not code:
            raise RelayError("this approval link is not valid or has expired")
        name, verifier = found
        pair = self._oauth().exchange(code, verifier)
        oa_id = oa.OaClient(pair.access_token, self._http, base=self._oa_base).account_id()
        owner = self.store.client_for_oa(oa_id)
        if owner is not None and owner.name != name:
            raise RelayError("that Official Account already belongs to another client")
        self.store.replace_oa_tokens(
            name,
            oa_id=oa_id,
            access=pair.access_token,
            refresh=pair.refresh_token,
            expires_at=self._clock() + timedelta(seconds=pair.expires_in),
        )
        logger.info("zalo oa approved client=%s", name, extra={"client": name})
        return name

    def _need_new_name(self, name: str) -> None:
        if not valid_name(name):
            raise RelayError("a client name is lower-case letters, digits and hyphens")
        if self.store.get_client(name) is not None:
            raise RelayError("that client already exists")

    def _make_inbox(
        self,
        name: str,
        account_id: int,
        chatwoot_token: str,
        hook_token: str,
        agent_bot_id: int | None,
        *,
        reply_window_hours: int | None,
    ) -> int:
        api = ChatwootInbox(self._chatwoot_url, account_id, chatwoot_token, self._http)
        try:
            inbox_id = api.create_inbox(
                "Zalo",
                self._chatwoot_hook_url(name, hook_token),
                reply_window_hours=reply_window_hours,
            )
            if agent_bot_id is not None:
                api.set_agent_bot(inbox_id, agent_bot_id)
        except ChatwootInboxError as exc:
            raise RelayError(
                f"Chatwoot refused the inbox ({exc.operation}, HTTP {exc.status})"
            ) from None
        return inbox_id

    def _oauth(self) -> oa.OAuthClient:
        assert self._oa_app is not None  # noqa: S101 - callers check first
        return oa.OAuthClient(
            self._oa_app.app_id, self._oa_app.app_secret, self._http, base=self._oauth_base
        )

    # -- receiving ---------------------------------------------------------

    def accept_bot(self, name: str, secret_header: str | None, body: Mapping[str, Any]) -> bool:
        """Queue a Bot Platform event; False when the secret does not match this client's."""
        client = self.store.get_client(name)
        if client is None or client.route != "bot" or client.status == "paused":
            return False
        if not bot.secret_matches(secret_header, client.bot_secret):
            return False
        event = bot.parse_event(body)
        if event is not None:
            self.store.enqueue(name, event)
        return True

    def accept_oa(self, raw_body: bytes, signature: str | None, body: Mapping[str, Any]) -> bool:
        """Queue an Official Account event; False when the signature is wrong."""
        app = self._oa_app
        stamp = body.get("timestamp")
        if app is None or not isinstance(stamp, str | int) or isinstance(stamp, bool):
            return False
        if not oa.signature_matches(
            signature,
            app_id=app.app_id,
            raw_body=raw_body,
            timestamp=str(stamp),
            oa_secret=app.oa_secret,
        ):
            return False
        event = oa.parse_event(body)
        if event is None:
            return True
        client = self.store.client_for_oa(event.oa_id)
        if client is not None and client.status != "paused":
            self.store.enqueue(client.name, event, delay=ECHO_DELAY if event.echo else timedelta(0))
        else:
            logger.info("zalo oa event for an unknown or paused account kind=%s", event.kind)
        return True

    # -- relaying inbound --------------------------------------------------

    def work_once(self) -> bool:
        """Relay the oldest queued event into Chatwoot; False when none is waiting."""
        queued = self.store.next_event()
        if queued is None:
            return False
        try:
            self._relay_in(queued.client, queued.event)
        except (ChatwootInboxError, ZaloError, ValueError) as exc:
            logger.warning(
                "zalo relay failed client=%s event=%s attempt=%s error=%s",
                queued.client,
                queued.id,
                queued.attempts + 1,
                type(exc).__name__,
            )
            self.store.finish_event(queued.id, failed=True)
        else:
            self.store.finish_event(queued.id, failed=False)
        return True

    def drain(self) -> int:
        """Relay every queued event; returns how many were tried."""
        tried = 0
        while self.work_once():
            tried += 1
        return tried

    def _relay_in(self, name: str, event: InboundEvent) -> None:
        client = self.store.get_client(name)
        if client is None or client.status == "paused" or client.inbox_id is None:
            return
        if event.echo and self.store.seen(name, f"zmsg:{event.message_id}"):
            return
        api = self._chatwoot(client)
        try:
            self._post_in(api, client, event)
        except ChatwootInboxError as exc:
            if exc.status != 404:
                raise
            # Chatwoot no longer has the conversation: make it again once.
            self.store.drop_thread(client.name, event.user_id)
            self._post_in(api, client, event)

    def _post_in(self, api: ChatwootInbox, client: Client, event: InboundEvent) -> None:
        name = client.name
        thread = self._thread(api, client, event)
        if event.echo:
            # A reply typed in the Zalo app counts as a person's reply: the
            # service reads it as one and pauses the assistant.
            api.post_message(
                thread.conversation_id,
                event.text or _PLACEHOLDERS.get(event.kind, ""),
                incoming=False,
                attributes={"external_echo": True},
            )
            return
        self.store.touch_inbound(
            name,
            event.user_id,
            self._moment(event.sent_at_ms),
        )
        if event.kind in ("text", "link"):
            api.post_message(thread.conversation_id, event.text, incoming=True)
            return
        placeholder = _PLACEHOLDERS.get(event.kind, _PLACEHOLDERS["unsupported"])
        content = f"{placeholder} {event.text}".strip() if event.text else placeholder
        kind = event.kind if event.kind in MEDIA_KINDS else "unsupported"
        files = [f for f in (self._download(url) for url in event.media_urls) if f is not None]
        api.post_message(
            thread.conversation_id,
            content,
            incoming=True,
            attributes={"zalo_media": kind},
            files=files,
        )

    def _moment(self, sent_ms: int) -> datetime:
        if sent_ms <= 0:
            return self._clock()
        return datetime.fromtimestamp(sent_ms / 1000, tz=UTC).replace(tzinfo=None)

    def _thread(self, api: ChatwootInbox, client: Client, event: InboundEvent) -> Thread:
        thread = self.store.get_thread(client.name, event.user_id)
        if thread is not None:
            return thread
        assert client.inbox_id is not None  # noqa: S101 - checked by the caller
        contact_id, conversation_id = api.open_conversation(
            client.inbox_id, event.user_id, event.display_name, client=client.name
        )
        self.store.save_thread(client.name, event.user_id, contact_id, conversation_id)
        found = self.store.get_thread(client.name, event.user_id)
        assert found is not None  # noqa: S101 - saved a line above
        return found

    def _download(self, url: str) -> tuple[str, bytes, str] | None:
        """A customer's file, fetched only from Zalo's own hosts; None when it cannot be."""
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        allowed = any(host == h or host.endswith(f".{h}") for h in self._media_hosts)
        if parts.scheme != "https" or not allowed:
            logger.info("zalo media not fetched: host not allowed")
            return None
        try:
            response = self._http.get(url, timeout=20, follow_redirects=False)
        except httpx.HTTPError:
            return None
        if not response.is_success or len(response.content) > MAX_MEDIA_BYTES:
            return None
        name = parts.path.rsplit("/", 1)[-1] or "file"
        kind = response.headers.get("content-type", "application/octet-stream").split(";")[0]
        return name, response.content, kind

    # -- sending replies ---------------------------------------------------

    def send_reply(self, name: str, hook_token: str, payload: Mapping[str, Any]) -> str:
        """Send what Chatwoot's inbox webhook reports to Zalo; returns what happened.

        Returns ``"forbidden"`` for a wrong token, ``"ignored"`` for an event
        that is not a reply to send, ``"sent"``, ``"refused"`` (Zalo or the
        window said no; a private note says so) or ``"handed_off"``.
        """
        if not self.store.hook_matches(name, hook_token):
            return "forbidden"
        client = self.store.get_client(name)
        reply = _reply_of(payload)
        if client is None or client.status == "paused" or reply is None:
            return "ignored"
        conversation_id, message_id = reply
        if client.inbox_id is None or _inbox_of(payload) != client.inbox_id:
            return "ignored"
        thread = self.store.thread_for_conversation(name, conversation_id)
        if thread is None or not self.store.first_time(name, f"cw:{message_id}"):
            return "ignored"
        api = self._chatwoot(client)
        # The webhook body is only a pointer: what is sent is Chatwoot's own
        # stored copy, so a forged or altered body cannot choose the words.
        try:
            stored = api.get_message(conversation_id, message_id)
        except ChatwootInboxError:
            logger.warning("zalo reply not read back client=%s", name)
            self._note(
                api,
                conversation_id,
                "This reply was not sent to Zalo: it could not be read back from Chatwoot.",
            )
            return "refused"
        if stored is None:
            logger.warning("zalo reply not found client=%s", name)
            self._note(
                api,
                conversation_id,
                "This reply was not sent to Zalo: Chatwoot has no such message.",
            )
            return "refused"
        content = _stored_reply(stored)
        if content is None:
            return "ignored"
        text, has_files = content
        if not text and not has_files:
            return "ignored"
        if has_files and not text:
            self._note(api, conversation_id, "Files are not sent to Zalo from Chatwoot yet.")
            return "refused"
        if client.route == "oa" and self._outside_window(thread):
            self._note(
                api,
                conversation_id,
                "Zalo only accepts a reply within 7 days of the customer's last message. "
                "Nothing was sent.",
            )
            return "refused"
        try:
            for part in reply_parts(text):
                zalo_id = self._send_part(client, thread.user_id, part)
                if zalo_id:
                    self.store.first_time(name, f"zmsg:{zalo_id}")
        except ZaloQuotaError:
            self._hand_off(client, api, conversation_id)
            return "handed_off"
        except ZaloError as exc:
            logger.warning("zalo send refused client=%s code=%s", name, exc.code)
            self._note(
                api,
                conversation_id,
                f"Zalo did not take this reply (code {exc.code}). Nothing more was sent.",
            )
            return "refused"
        if has_files:
            self._note(api, conversation_id, "The text was sent; files are not sent to Zalo yet.")
        return "sent"

    def _outside_window(self, thread: Thread) -> bool:
        last = thread.last_inbound_at
        return last is not None and self._clock() - last > timedelta(hours=oa.REPLY_WINDOW_HOURS)

    def _send_part(self, client: Client, user_id: str, text: str) -> str:
        if client.route == "bot":
            bot_client = bot.BotClient(client.bot_token, self._http, base=self._bot_base)
            return bot_client.send_text(user_id, text)
        for attempt in (0, 1):
            token = self._oa_token(client.name, force=attempt == 1)
            try:
                return oa.OaClient(token, self._http, base=self._oa_base).send_text(user_id, text)
            except ZaloError as exc:
                if exc.code not in oa.INVALID_TOKEN_CODES or attempt == 1:
                    raise
        raise ZaloError("oa send", 0)  # pragma: no cover - the loop returns or raises

    def _oa_token(self, name: str, *, force: bool = False) -> str:
        """A usable access token, refreshing first when it is close to expiry.

        The new pair is stored, encrypted, before the access token is used;
        the old refresh token can never be used again.
        """
        with self._token_lock:
            client = self.store.get_client(name)
            if client is None:
                raise ZaloError("oa token", 0)
            expires = client.oa_expires_at
            if (
                not force
                and client.oa_access
                and expires
                and expires - self._clock() > REFRESH_BEFORE
            ):
                return client.oa_access
            try:
                pair = self._oauth().refresh(client.oa_refresh)
            except ZaloError as exc:
                # Only Zalo's refusal means the approval is gone; a network
                # error leaves the refresh token valid for the next try.
                if exc.code != 0:
                    self.store.set_status(name, "needs_oa")
                raise
            self.store.replace_oa_tokens(
                name,
                oa_id=client.oa_id,
                access=pair.access_token,
                refresh=pair.refresh_token,
                expires_at=self._clock() + timedelta(seconds=pair.expires_in),
            )
            return pair.access_token

    def refresh_due(self) -> None:
        """Refresh each OA client's tokens ahead of expiry; errors are logged, never raised."""
        for client in self.store.list_clients():
            if client.route != "oa" or client.status != "active" or not client.oa_refresh:
                continue
            expires = client.oa_expires_at
            if expires is not None and expires - self._clock() > REFRESH_AHEAD:
                continue
            try:
                self._oa_token(client.name, force=True)
            except ZaloError as exc:
                logger.warning("zalo token refresh failed client=%s code=%s", client.name, exc.code)

    def resume(self, name: str) -> None:
        """Make a paused or stuck client work again, or raise ``RelayError`` saying why not."""
        client = self.store.get_client(name)
        if client is None:
            raise RelayError("no such client")
        if client.route == "bot":
            try:
                bot.BotClient(client.bot_token, self._http, base=self._bot_base).set_webhook(
                    self.bot_webhook_url(name), client.bot_secret
                )
            except ZaloError as exc:
                self.store.set_status(name, "needs_webhook")
                raise RelayError(f"Zalo refused the webhook (code {exc.code})") from None
            self.store.set_status(name, "active")
            return
        self.store.set_status(name, "active" if client.oa_refresh else "needs_oa")

    def _hand_off(self, client: Client, api: ChatwootInbox, conversation_id: int) -> None:
        """Give a conversation to a person: label, open, and a note saying why."""
        logger.warning("zalo quota used up client=%s conversation=%s", client.name, conversation_id)
        text = (
            "This Zalo bot has used up its monthly message quota, so nothing more can be "
            "sent to Zalo until the quota renews or the plan is raised. A person needs "
            "to reach this customer another way."
        )
        steps: list[Callable[[], object]] = [
            partial(api.add_labels, conversation_id, (HANDOFF_LABEL,)),
            partial(api.set_status, conversation_id, "open"),
            partial(self._note, api, conversation_id, text),
        ]
        for step in steps:
            try:
                step()
            except ChatwootInboxError as exc:
                logger.warning("zalo hand-off step failed status=%s", exc.status)

    @staticmethod
    def _note(api: ChatwootInbox, conversation_id: int, text: str) -> None:
        try:
            api.post_message(conversation_id, text, incoming=False, private=True)
        except ChatwootInboxError as exc:
            logger.warning("zalo note not posted status=%s", exc.status)


def _inbox_of(payload: Mapping[str, Any]) -> int | None:
    inbox = payload.get("inbox")
    found = inbox.get("id") if isinstance(inbox, Mapping) else None
    if found is None:
        conversation = payload.get("conversation")
        found = conversation.get("inbox_id") if isinstance(conversation, Mapping) else None
    return found if isinstance(found, int) else None


def _reply_of(payload: Mapping[str, Any]) -> tuple[int, int] | None:
    """``(conversation, message)`` the webhook points at, else None.

    Only a pointer: ``send_reply`` reads the message back from Chatwoot.
    """
    if payload.get("event") != "message_created" or payload.get("private") is True:
        return None
    conversation = payload.get("conversation")
    conversation_id = conversation.get("id") if isinstance(conversation, Mapping) else None
    message_id = payload.get("id")
    if not isinstance(conversation_id, int) or not isinstance(message_id, int):
        return None
    return conversation_id, message_id


def _stored_reply(message: Mapping[str, Any] | None) -> tuple[str, bool] | None:
    """``(text, has files)`` of a stored message that is a reply to send, else None.

    A reply is an outgoing, public message from a person or the assistant's
    bot that the relay did not write itself.
    """
    if message is None or message.get("message_type") != 1 or message.get("private") is True:
        return None
    attributes = message.get("content_attributes")
    if isinstance(attributes, Mapping) and attributes.get(RELAY_MARK):
        return None
    sender = message.get("sender")
    sender_type = sender.get("type") if isinstance(sender, Mapping) else None
    if sender_type not in ("user", "agent_bot"):
        return None
    content = message.get("content")
    return (
        content.strip() if isinstance(content, str) else "",
        bool(message.get("attachments")),
    )
