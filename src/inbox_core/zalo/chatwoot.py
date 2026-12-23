"""The relay's side of Chatwoot: an API inbox, its contacts and its messages.

Uses Chatwoot's application API with the client's own account token, over
plain HTTP: the generated client covers the operations the service needs,
not an API inbox's. Errors are :class:`ChatwootInboxError`, which names the
operation and the HTTP status, never a body (a body can echo message text).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

import httpx

from inbox_core.chatwoot.meta import RELAY_ATTRIBUTE

__all__ = ["RELAY_MARK", "ChatwootInbox", "ChatwootInboxError"]

RELAY_MARK = "zalo_relay"
"""``content_attributes`` key on every message the relay writes into Chatwoot.

Chatwoot's webhook sends the relay its own writes too; the mark is how the
relay recognises them and never sends them back to Zalo.
"""
CONTACT_PREFIX = "zalo:"


class ChatwootInboxError(RuntimeError):
    """A Chatwoot call failed. ``status`` is the HTTP status, or 0 for no response."""

    def __init__(self, operation: str, status: int) -> None:
        super().__init__(f"chatwoot {operation} failed (HTTP {status})")
        self.operation = operation
        self.status = status


class ChatwootInbox:
    """One client's Chatwoot account, as the relay uses it."""

    def __init__(self, base_url: str, account_id: int, token: str, http: httpx.Client) -> None:
        self._base = f"{base_url.rstrip('/')}/api/v1/accounts/{account_id}"
        self._token = token
        self._http = http

    def __repr__(self) -> str:
        return "ChatwootInbox()"

    def _call(self, operation: str, method: str, path: str, **kwargs: Any) -> Mapping[str, Any]:
        try:
            response = self._http.request(
                method,
                f"{self._base}{path}",
                headers={"api_access_token": self._token},
                timeout=20,
                **kwargs,
            )
        except httpx.HTTPError:
            raise ChatwootInboxError(operation, 0) from None
        if not response.is_success:
            raise ChatwootInboxError(operation, response.status_code)
        try:
            body = response.json()
        except ValueError:
            return {}
        return body if isinstance(body, Mapping) else {}

    # -- the inbox ---------------------------------------------------------

    def create_inbox(self, name: str, webhook_url: str, *, reply_window_hours: int | None) -> int:
        """Make the API inbox Zalo's messages go into; returns its id."""
        channel: dict[str, Any] = {"type": "api", "webhook_url": webhook_url}
        if reply_window_hours is not None:
            channel["additional_attributes"] = {"agent_reply_time_window": reply_window_hours}
        body = self._call(
            "create inbox", "POST", "/inboxes", json={"name": name, "channel": channel}
        )
        inbox_id = body.get("id")
        if not isinstance(inbox_id, int):
            raise ChatwootInboxError("create inbox", 0)
        return inbox_id

    def set_agent_bot(self, inbox_id: int, agent_bot_id: int) -> None:
        """Attach the assistant's agent bot to the inbox."""
        self._call(
            "set agent bot",
            "POST",
            f"/inboxes/{inbox_id}/set_agent_bot",
            json={"agent_bot": agent_bot_id},
        )

    # -- contacts and conversations ---------------------------------------

    def open_conversation(
        self, inbox_id: int, user_id: str, display_name: str, *, client: str
    ) -> tuple[int, int]:
        """A contact and a new conversation for a Zalo user: ``(contact_id, conversation_id)``.

        Chatwoot refuses a second contact with the same identifier (HTTP 422),
        which is what a retry after a half-finished first try, or a customer
        whose conversation was deleted, meets; the contact made before is
        found and used again.
        """
        identifier = f"{CONTACT_PREFIX}{client}:{user_id}"
        try:
            contact = self._call(
                "create contact",
                "POST",
                "/contacts",
                json={
                    "inbox_id": inbox_id,
                    "name": display_name or "Zalo customer",
                    "identifier": identifier,
                },
            )
            contact_id, source_id = _contact_in(contact, inbox_id)
        except ChatwootInboxError as exc:
            if exc.status != 422:
                raise
            contact_id, source_id = self._existing_contact(identifier, inbox_id)
        conversation = self._call(
            "create conversation",
            "POST",
            "/conversations",
            json={
                "source_id": source_id,
                "inbox_id": inbox_id,
                "contact_id": contact_id,
                # How the service knows this conversation is Zalo's and not any other
                # API inbox's (inbox_core.chatwoot.meta.channel_of).
                "additional_attributes": {RELAY_ATTRIBUTE: "zalo"},
            },
        )
        conversation_id = conversation.get("id")
        if not isinstance(conversation_id, int):
            raise ChatwootInboxError("create conversation", 0)
        return contact_id, conversation_id

    def _existing_contact(self, identifier: str, inbox_id: int) -> tuple[int, str]:
        found = self._call("find contact", "GET", "/contacts/search", params={"q": identifier})
        payload = found.get("payload")
        for item in payload if isinstance(payload, list) else []:
            if not isinstance(item, Mapping) or item.get("identifier") != identifier:
                continue
            contact_id = item.get("id")
            if not isinstance(contact_id, int):
                continue
            try:
                return contact_id, _contact_in(item, inbox_id)[1]
            except ChatwootInboxError:
                linked = self._call(
                    "link contact",
                    "POST",
                    f"/contacts/{contact_id}/contact_inboxes",
                    json={"inbox_id": inbox_id},
                )
                source_id = linked.get("source_id")
                if isinstance(source_id, str) and source_id:
                    return contact_id, source_id
        raise ChatwootInboxError("find contact", 0)

    def get_message(self, conversation_id: int, message_id: int) -> Mapping[str, Any] | None:
        """Chatwoot's own copy of a recent message, or None when it is not there."""
        # Chatwoot lists the 20 messages before an id; ask for those just up to this one so a
        # busy conversation's older reply is in the page.
        listed = self._call(
            "read messages",
            "GET",
            f"/conversations/{conversation_id}/messages",
            params={"before": message_id + 1},
        )
        payload = listed.get("payload")
        for item in payload if isinstance(payload, list) else []:
            if isinstance(item, Mapping) and item.get("id") == message_id:
                return item
        return None

    def post_message(
        self,
        conversation_id: int,
        content: str,
        *,
        incoming: bool,
        attributes: Mapping[str, Any] | None = None,
        private: bool = False,
        files: Sequence[tuple[str, bytes, str]] = (),
    ) -> int:
        """Write a message into a conversation; returns its id.

        ``incoming`` is the customer's; otherwise it is recorded as sent by
        the account (an echo of a reply typed in the Zalo app).
        ``files`` are ``(name, bytes, content type)`` attachments.
        """
        marks = {RELAY_MARK: True, **(attributes or {})}
        fields: dict[str, Any] = {
            "content": content,
            "message_type": "incoming" if incoming else "outgoing",
            "private": private,
            "content_attributes": marks,
        }
        path = f"/conversations/{conversation_id}/messages"
        if files:
            form = {
                "content": content,
                "message_type": fields["message_type"],
                "private": "true" if private else "false",
                "content_attributes": json.dumps(marks),
            }
            upload = [("attachments[]", (name, data, kind)) for name, data, kind in files]
            body = self._call("post message", "POST", path, data=form, files=upload)
        else:
            body = self._call("post message", "POST", path, json=fields)
        message_id = body.get("id")
        if not isinstance(message_id, int):
            raise ChatwootInboxError("post message", 0)
        return message_id

    def add_labels(self, conversation_id: int, labels: Sequence[str]) -> None:
        """Add labels to a conversation (existing ones are kept)."""
        current = self._call("read labels", "GET", f"/conversations/{conversation_id}/labels").get(
            "payload"
        )
        keep = (
            [item for item in current if isinstance(item, str)] if isinstance(current, list) else []
        )
        merged = list(dict.fromkeys([*keep, *labels]))
        self._call(
            "add labels",
            "POST",
            f"/conversations/{conversation_id}/labels",
            json={"labels": merged},
        )

    def set_status(self, conversation_id: int, status: str) -> None:
        """Set a conversation's status: ``open``, ``pending`` or ``resolved``."""
        self._call(
            "set status",
            "POST",
            f"/conversations/{conversation_id}/toggle_status",
            json={"status": status},
        )


def _contact_in(body: Mapping[str, Any], inbox_id: int) -> tuple[int, str]:
    """``(contact id, source id in this inbox)`` from a contact Chatwoot returned."""
    payload = body.get("payload")
    data = payload if isinstance(payload, Mapping) else body
    inner = data.get("contact")
    contact = inner if isinstance(inner, Mapping) else data
    contact_id = contact.get("id")
    links = data.get("contact_inboxes") or contact.get("contact_inboxes") or []
    for link in links:
        if (
            isinstance(link, Mapping)
            and _inbox_of(link) == inbox_id
            and link.get("source_id")
            and isinstance(contact_id, int)
        ):
            return contact_id, str(link["source_id"])
    raise ChatwootInboxError("read contact", 0)


def _inbox_of(link: Mapping[str, Any]) -> int | None:
    inbox = link.get("inbox")
    found = inbox.get("id") if isinstance(inbox, Mapping) else link.get("inbox_id")
    return found if isinstance(found, int) else None
