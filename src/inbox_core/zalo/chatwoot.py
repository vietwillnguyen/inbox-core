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

    def point_webhook(self, inbox_id: int, webhook_url: str) -> None:
        """Change where Chatwoot sends the inbox's events."""
        self._call(
            "update inbox",
            "PATCH",
            f"/inboxes/{inbox_id}",
            json={"channel": {"webhook_url": webhook_url}},
        )

    # -- contacts and conversations ---------------------------------------

    def open_conversation(
        self, inbox_id: int, user_id: str, display_name: str, *, client: str
    ) -> tuple[int, int]:
        """A new contact and conversation for a Zalo user: ``(contact_id, conversation_id)``."""
        identifier = f"{CONTACT_PREFIX}{client}:{user_id}"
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
        payload = contact.get("payload")
        data = payload if isinstance(payload, Mapping) else contact
        inner = data.get("contact")
        contact_data = inner if isinstance(inner, Mapping) else data
        contact_id = contact_data.get("id")
        source_id = ""
        for link in data.get("contact_inboxes") or contact_data.get("contact_inboxes") or []:
            if isinstance(link, Mapping) and _inbox_of(link) == inbox_id:
                source_id = str(link.get("source_id", ""))
        if not isinstance(contact_id, int) or not source_id:
            raise ChatwootInboxError("create contact", 0)
        conversation = self._call(
            "create conversation",
            "POST",
            "/conversations",
            json={"source_id": source_id, "inbox_id": inbox_id, "contact_id": contact_id},
        )
        conversation_id = conversation.get("id")
        if not isinstance(conversation_id, int):
            raise ChatwootInboxError("create conversation", 0)
        return contact_id, conversation_id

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


def _inbox_of(link: Mapping[str, Any]) -> int | None:
    inbox = link.get("inbox")
    found = inbox.get("id") if isinstance(inbox, Mapping) else link.get("inbox_id")
    return found if isinstance(found, int) else None
