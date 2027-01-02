"""A small in-memory Chatwoot behind an httpx transport. Made-up data only.

It serves the endpoints the connection calls, with Chatwoot's response shapes
(as the generated client parses them) and its authorization rules: the bot
token may read conversations and post; an agent's token sees only the
agent's inboxes; deleting needs an administrator.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

ACCOUNT = 1
DAY = 24 * 3600
# Conversations::MessageWindowService at v4.20.3 (WhatsApp Cloud: always 24
# hours), with Meta's Human Agent feature off for Messenger and Instagram: how
# long after the visitor's last message an inbox of each channel type may be
# answered. A type not listed (the website widget) has no window.
WINDOWS = {"Channel::FacebookPage": DAY, "Channel::Instagram": DAY, "Channel::Whatsapp": DAY}
BOT_TOKEN = "bot-token-0123456789abcdef"
ADMIN_TOKEN = "admin-token-0123456789abcdef"
AGENT_TOKEN = "agent-token-0123456789abcdef"
OTHER_AGENT_TOKEN = "other-agent-token-0123456789"
OUTSIDER_TOKEN = "outsider-token-0123456789ab"


@dataclass
class User:
    id: int
    name: str
    roles: dict[int, str]
    inboxes: set[int]


_LISTED_SENDERS = {"Contact": "contact", "User": "user", "AgentBot": "agent_bot"}


def _listed(message: dict[str, Any]) -> dict[str, Any]:
    """A message as Chatwoot's list sends it: ``sender_type`` null, the sender nested.

    Seen on a running Chatwoot v4.20.3: ``GET .../messages`` has
    ``"sender_type": null`` and ``"sender": {"type": "agent_bot", ...}``.
    """
    kind = _LISTED_SENDERS.get(str(message.get("sender_type")))
    listed = {**message, "sender_type": None}
    if kind:
        listed["sender"] = {"id": message.get("sender_id"), "type": kind}
    return listed


@dataclass
class FakeChatwoot:
    """Conversations, messages, users and a record of every write."""

    conversations: dict[int, dict[str, Any]] = field(default_factory=dict)
    messages: dict[int, dict[str, Any]] = field(default_factory=dict)
    contacts: set[int] = field(default_factory=set)
    users: dict[str, User] = field(default_factory=dict)
    writes: list[tuple[str, int, Any]] = field(default_factory=list)
    fail_posts: bool = False
    down: bool = False
    failures: dict[str, int] = field(default_factory=dict)
    # Chatwoot deletes a conversation in a background job: it is still there
    # for this many reads after the DELETE is accepted.
    delete_lag: int = 0
    deleting: dict[int, int] = field(default_factory=dict)
    next_id: int = 100
    clock: Callable[[], float] = time.time
    # Off unless a test turns it on: public replies are kept as messages, and
    # in a Meta channel's conversation Chatwoot's send to Meta is done at once
    # (Meta's message id stored), or refused for the replies numbered here
    # (1 is the first reply posted).
    records_sends: bool = False
    meta_refuses: set[int] = field(default_factory=set)
    sends: int = 0

    def __post_init__(self) -> None:
        self.users.setdefault(
            ADMIN_TOKEN, User(1, "Example Admin", {ACCOUNT: "administrator"}, {1, 2})
        )
        self.users.setdefault(AGENT_TOKEN, User(5, "Example Agent", {ACCOUNT: "agent"}, {1}))
        self.users.setdefault(OTHER_AGENT_TOKEN, User(6, "Second Agent", {ACCOUNT: "agent"}, {2}))
        self.users.setdefault(OUTSIDER_TOKEN, User(9, "Outsider", {7: "agent"}, {9}))

    # ---- arranging -------------------------------------------------------

    def conversation(
        self,
        conversation_id: int,
        *,
        inbox: int = 1,
        contact: int = 50,
        account: int = ACCOUNT,
        channel: str = "Channel::WebWidget",
        contact_name: str = "Visitor",
        attributes: dict[str, Any] | None = None,
    ) -> None:
        self.conversations[conversation_id] = {
            "additional_attributes": attributes or {},
            "id": conversation_id,
            "account_id": account,
            "inbox_id": inbox,
            "channel": channel,
            "status": "pending",
            "labels": [],
            "contact": contact,
            "contact_name": contact_name,
            "last_activity_at": 1_700_000_000,
            "created_at": 1_700_000_000,
            # Conversation#first_reply_created_at, which the show view sends
            # as an integer: 0 until a person's first public reply.
            "first_reply_created_at": 0,
        }
        self.contacts.add(contact)

    def message(
        self,
        message_id: int,
        conversation_id: int,
        content: str,
        *,
        message_type: int = 0,
        private: bool = False,
        sender_type: str | None = "Contact",
        attachments: int = 0,
        echo: bool = False,
        created_at: int | None = None,
        attributes: dict[str, Any] | None = None,
        file_type: str = "image",
    ) -> None:
        """Add a message. ``echo`` is a reply typed outside Chatwoot (no sender).

        ``attributes`` are more ``content_attributes``, such as the
        ``image_type`` Chatwoot puts on an Instagram story mention. A
        person's public reply (a user's, or an echo) marks the conversation's
        first reply, as ``Message#dispatch_create_events`` does.
        """
        found: dict[str, Any] = {
            "id": message_id,
            "conversation_id": conversation_id,
            "content": content,
            "message_type": message_type,
            "private": private,
            "sender_type": None if echo else sender_type,
            "sender_id": None if echo else 50,
            "content_attributes": {
                **({"external_echo": True} if echo else {}),
                **(attributes or {}),
            },
            "created_at": int(self.clock()) if created_at is None else created_at,
        }
        if attachments:
            found["attachments"] = [
                {"id": n, "message_id": message_id, "file_type": file_type}
                for n in range(attachments)
            ]
        self.messages[message_id] = found
        conversation = self.conversations.get(conversation_id)
        human = message_type == 1 and not private and (echo or sender_type == "User")
        if human and conversation is not None and not conversation["first_reply_created_at"]:
            conversation["first_reply_created_at"] = found["created_at"]

    def public_messages(self, conversation_id: int) -> list[str]:
        return [
            body["content"]
            for kind, cid, body in self.writes
            if kind == "message" and cid == conversation_id and not body.get("private")
        ]

    def notes(self, conversation_id: int) -> list[str]:
        return [
            body["content"]
            for kind, cid, body in self.writes
            if kind == "message" and cid == conversation_id and body.get("private")
        ]

    # ---- serving ---------------------------------------------------------

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("chatwoot is down", request=request)
        token = request.headers.get("api_access_token", "")
        path = request.url.path
        for suffix, remaining in self.failures.items():
            if remaining > 0 and path.endswith(suffix):
                self.failures[suffix] = remaining - 1
                return httpx.Response(500, json={})
        if path == "/api/v1/profile":
            user = self.users.get(token)
            if user is None:
                return httpx.Response(401, json={"error": "Invalid Access Token"})
            return httpx.Response(
                200,
                json={
                    "id": user.id,
                    "name": user.name,
                    "accounts": [
                        {"id": a, "name": "Example", "role": r} for a, r in user.roles.items()
                    ],
                },
            )
        match = re.fullmatch(r"/api/v1/accounts/(\d+)(/.*)", path)
        if not match:
            return httpx.Response(404, json={"error": "not found"})
        account, rest = int(match.group(1)), match.group(2)
        user = self.users.get(token)
        is_bot = token == BOT_TOKEN
        if not is_bot and (user is None or account not in user.roles):
            return httpx.Response(401, json={"error": "unauthorized"})
        if rest == "/inboxes":
            assert user is not None
            return httpx.Response(
                200,
                json={
                    "payload": [
                        {"id": i, "name": f"Inbox {i}", "channel_type": self._channel_of(i)}
                        for i in sorted(user.inboxes)
                    ]
                },
            )
        if rest == "/conversations" and request.method == "GET":
            return self._list(request)
        found = re.fullmatch(r"/conversations/(\d+)(/.*)?", rest)
        if found:
            return self._conversation(
                request, int(found.group(1)), found.group(2) or "", is_bot, user
            )
        found = re.fullmatch(r"/contacts/(\d+)(/conversations)?", rest)
        if found:
            contact = int(found.group(1))
            if contact not in self.contacts:
                # Contacts::BaseController#ensure_contact: find raises RecordNotFound.
                return httpx.Response(404, json={"error": "Resource could not be found"})
            if found.group(2):
                left = [c for c in self.conversations.values() if c["contact"] == contact]
                # Contacts::ConversationsController#index at v4.20.3: the 25 most
                # recently active.
                left.sort(key=lambda c: (c["last_activity_at"], c["id"]), reverse=True)
                return httpx.Response(200, json={"payload": [self._show(c) for c in left[:25]]})
            if request.method == "DELETE":
                if user is None or user.roles.get(account) != "administrator":
                    return httpx.Response(401, json={"error": "unauthorized"})
                self.contacts.discard(contact)
                self.writes.append(("delete contact", contact, None))
                return httpx.Response(200, json={})
        return httpx.Response(404, json={"error": "not found"})

    def _channel_of(self, inbox: int) -> str:
        """The channel type of an inbox: that of a conversation in it, else the website chat."""
        for conversation in self.conversations.values():
            if conversation["inbox_id"] == inbox:
                return str(conversation["channel"])
        return "Channel::WebWidget"

    def _record_send(self, conversation: dict[str, Any], message_id: int, content: str) -> None:
        self.sends += 1
        refused = self.sends in self.meta_refuses
        meta = conversation["channel"] in WINDOWS
        self.messages[message_id] = {
            "id": message_id,
            "conversation_id": conversation["id"],
            "content": content,
            "message_type": 1,
            "private": False,
            "sender_type": "AgentBot",
            "sender_id": 1,
            "content_attributes": {},
            "created_at": int(self.clock()),
            "status": "failed" if refused else "sent",
            "source_id": f"meta-{message_id}" if meta and not refused else None,
        }

    def _can_reply(self, conversation: dict[str, Any], mine: list[dict[str, Any]]) -> bool:
        channel = conversation["channel"]
        window = WINDOWS.get(channel)
        if window is None:
            return True
        incoming = [m["created_at"] for m in mine if m["message_type"] == 0]
        return bool(incoming) and self.clock() < incoming[-1] + window

    def _show(self, conversation: dict[str, Any]) -> dict[str, Any]:
        mine = [
            m
            for m in sorted(self.messages.values(), key=lambda m: m["id"])
            if m["conversation_id"] == conversation["id"] and m["message_type"] != 2
        ]
        return {
            "last_non_activity_message": mine[-1] if mine else None,
            "id": conversation["id"],
            "account_id": conversation["account_id"],
            "inbox_id": conversation["inbox_id"],
            "status": conversation["status"],
            "labels": list(conversation["labels"]),
            "additional_attributes": conversation.get("additional_attributes", {}),
            "last_activity_at": conversation["last_activity_at"],
            "created_at": conversation["created_at"],
            "can_reply": self._can_reply(conversation, mine),
            "first_reply_created_at": conversation.get("first_reply_created_at", 0),
            "meta": {
                "sender": {"id": conversation["contact"], "name": conversation["contact_name"]},
                "channel": conversation["channel"],
            },
        }

    def _list(self, request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        everything = sorted(self.conversations.values(), key=lambda c: c["id"])
        chunk = everything[(page - 1) * 25 : page * 25]
        return httpx.Response(
            200,
            json={
                "data": {
                    "meta": {"all_count": len(everything)},
                    "payload": [self._show(c) for c in chunk],
                }
            },
        )

    def _conversation(
        self,
        request: httpx.Request,
        conversation_id: int,
        rest: str,
        is_bot: bool,
        user: User | None,
    ) -> httpx.Response:
        if conversation_id in self.deleting:
            self.deleting[conversation_id] -= 1
            if self.deleting[conversation_id] < 0:
                del self.deleting[conversation_id]
                self.conversations.pop(conversation_id, None)
        conversation = self.conversations.get(conversation_id)
        if conversation is None:
            return httpx.Response(404, json={"error": "Resource could not be found"})
        outside = user is not None and conversation["inbox_id"] not in user.inboxes
        if not is_bot and outside and user.roles.get(ACCOUNT) != "administrator":  # type: ignore[union-attr]
            return httpx.Response(401, json={"error": "unauthorized"})
        body: dict[str, Any] = json.loads(request.content) if request.content else {}
        if rest == "" and request.method == "GET":
            return httpx.Response(200, json=self._show(conversation))
        if rest == "" and request.method == "DELETE":
            if user is None or user.roles.get(ACCOUNT) != "administrator":
                return httpx.Response(401, json={"error": "unauthorized"})
            if self.delete_lag:
                self.deleting[conversation_id] = self.delete_lag
            else:
                del self.conversations[conversation_id]
            self.writes.append(("delete conversation", conversation_id, None))
            return httpx.Response(200)
        if rest == "/messages" and request.method == "GET" and is_bot:
            # Not in BOT_ACCESSIBLE_ENDPOINTS at v4.20.3.
            return httpx.Response(401, json={"error": "Invalid Access Token"})
        if rest == "/messages" and request.method == "GET":
            after = int(request.url.params.get("after", "0"))
            found = [
                m
                for m in sorted(self.messages.values(), key=lambda m: m["id"])
                if m["conversation_id"] == conversation_id and m["id"] > after
            ]
            if "before" in request.url.params:
                # Chatwoot sends the latest 20 before the given id (MessageFinder).
                before = int(request.url.params["before"])
                found = [m for m in found if m["id"] < before][-20:]
            return httpx.Response(200, json={"meta": {}, "payload": [_listed(m) for m in found]})
        if rest == "/messages" and request.method == "POST":
            if self.fail_posts:
                return httpx.Response(422, json={"error": "could not create"})
            self.next_id += 1
            self.writes.append(("message", conversation_id, body))
            if self.records_sends and not body.get("private"):
                # Newer than every message, as Chatwoot's ids are.
                self.next_id = max([self.next_id, *self.messages]) + 1
                self._record_send(conversation, self.next_id, body["content"])
            return httpx.Response(200, json={"id": self.next_id, "content": body["content"]})
        if rest == "/toggle_status":
            conversation["status"] = body["status"]
            self.writes.append(("status", conversation_id, body["status"]))
            return httpx.Response(
                200, json={"payload": {"success": True, "current_status": body["status"]}}
            )
        if rest == "/labels":
            conversation["labels"] = list(body["labels"])
            self.writes.append(("labels", conversation_id, list(body["labels"])))
            return httpx.Response(200, json={"payload": list(body["labels"])})
        if rest == "/assignments":
            self.writes.append(("assign", conversation_id, body["assignee_id"]))
            return httpx.Response(200, json={"id": body["assignee_id"]})
        return httpx.Response(404, json={"error": "not found"})
