"""A fake Zalo (both official APIs) and a fake Chatwoot API inbox. Made-up data only.

One httpx transport answers for every host the relay calls, so a test runs
the real relay code over fake servers with no network. Each fake keeps what
it was sent, so a test reads what Zalo or Chatwoot would have received.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs

import httpx

CHATWOOT = "http://chatwoot.test"
ACCOUNT = 7
APP_ID = "1111111111111"
APP_SECRET = "example-app-secret"
OA_SECRET = "example-oa-secret"
OA_ID = "9990001"
BOT_TOKEN = "123456789:example-bot-token"
CHATWOOT_TOKEN = "example-chatwoot-token"


def s256(verifier: str) -> str:
    """The PKCE S256 challenge of a verifier (RFC 7636), as Zalo's server computes it."""
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def oa_signature(raw: str, stamp: str) -> str:
    """The ``X-ZEvent-Signature`` Zalo puts on a webhook it sends."""
    return hashlib.sha256((APP_ID + raw + stamp + OA_SECRET).encode()).hexdigest()


def _json(request: httpx.Request) -> dict[str, Any]:
    body: dict[str, Any] = json.loads(request.content or b"{}")
    return body


def _multipart(request: httpx.Request) -> tuple[dict[str, str], list[str]]:
    """The text fields and the uploaded file names of a multipart request."""
    boundary = request.headers["content-type"].split("boundary=")[1].encode()
    fields: dict[str, str] = {}
    files: list[str] = []
    for part in request.content.split(b"--" + boundary)[1:-1]:
        head, _, value = part.strip(b"\r\n").partition(b"\r\n\r\n")
        disposition = head.decode().split("\r\n")[0]
        name = disposition.split('name="')[1].split('"')[0]
        if "filename=" in disposition:
            files.append(disposition.split('filename="')[1].split('"')[0])
        else:
            fields[name] = value.decode()
    return fields, files


@dataclass
class FakeBotPlatform:
    """The Bot Platform for one valid token."""

    token: str = BOT_TOKEN
    webhook: dict[str, str] = field(default_factory=dict)
    sent: list[tuple[str, str]] = field(default_factory=list)
    quota_left: int | None = None
    quota_status: int = 200
    refuse_set_webhook: bool = False
    network_down: bool = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.network_down:
            raise httpx.ConnectError("down", request=request)
        prefix = f"/bot{self.token}/"
        if not request.url.path.startswith(prefix):
            return httpx.Response(401, json={"ok": False, "error_code": 401})
        method = request.url.path.removeprefix(prefix)
        body = _json(request)
        if method == "getMe":
            return httpx.Response(200, json={"ok": True, "result": {"id": "bot-1"}})
        if method == "setWebhook":
            if self.refuse_set_webhook:
                return httpx.Response(200, json={"ok": False, "error_code": 400})
            self.webhook = {"url": body["url"], "secret_token": body["secret_token"]}
            return httpx.Response(200, json={"ok": True, "result": {"url": body["url"]}})
        if method == "sendMessage":
            if not 1 <= len(body["text"]) <= 2000:
                return httpx.Response(200, json={"ok": False, "error_code": 400})
            if self.quota_left is not None and self.quota_left <= 0:
                return httpx.Response(
                    self.quota_status, json={"ok": False, "error_code": 429, "description": "q"}
                )
            if self.quota_left is not None:
                self.quota_left -= 1
            self.sent.append((body["chat_id"], body["text"]))
            return httpx.Response(
                200, json={"ok": True, "result": {"message_id": f"bm{len(self.sent)}"}}
            )
        return httpx.Response(404, json={"ok": False, "error_code": 404})


@dataclass
class FakeOpenApi:
    """The Official Account API and its OAuth v4, with single-use refresh tokens."""

    access: str = "access-0"
    refresh: str = "refresh-0"
    valid_access: set[str] = field(default_factory=set)
    spent_refresh: set[str] = field(default_factory=set)
    sent: list[tuple[str, str, str]] = field(default_factory=list)
    challenges: dict[str, str] = field(default_factory=dict)
    verifiers: list[str] = field(default_factory=list)
    issued: int = 0
    refuse_code: int | None = None
    network_down: bool = False
    oa_id: str = OA_ID
    before_send: Callable[[], None] | None = None

    def _issue(self) -> dict[str, str]:
        self.issued += 1
        self.access, self.refresh = f"access-{self.issued}", f"refresh-{self.issued}"
        self.valid_access = {self.access}
        return {
            "access_token": self.access,
            "refresh_token": self.refresh,
            "expires_in": "90000",
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.network_down:
            raise httpx.ConnectError("down", request=request)
        if request.url.path == "/v4/oa/access_token":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            if request.headers.get("secret_key") != APP_SECRET or form["app_id"] != APP_ID:
                return httpx.Response(200, json={"error": -14, "message": "bad app"})
            if form["grant_type"] == "authorization_code":
                self.verifiers.append(form["code_verifier"])
                challenge = s256(form["code_verifier"])
                if form["code"] != "good-code" or challenge not in self.challenges.values():
                    return httpx.Response(200, json={"error": -118, "message": "bad code"})
                return httpx.Response(200, json=self._issue())
            if form["refresh_token"] in self.spent_refresh or form["refresh_token"] != self.refresh:
                return httpx.Response(200, json={"error": -118, "message": "spent"})
            self.spent_refresh.add(form["refresh_token"])
            return httpx.Response(200, json=self._issue())
        if request.url.path == "/v2.0/oa/getoa":
            if request.headers.get("access_token") not in self.valid_access:
                return httpx.Response(200, json={"error": -216, "message": "token"})
            return httpx.Response(
                200, json={"error": 0, "message": "Success", "data": {"oa_id": self.oa_id}}
            )
        if request.url.path == "/v3.0/oa/message/cs":
            body = _json(request)
            if self.before_send is not None:
                self.before_send()
            if request.headers.get("access_token") not in self.valid_access:
                return httpx.Response(200, json={"error": -216, "message": "token"})
            if self.refuse_code is not None:
                return httpx.Response(200, json={"error": self.refuse_code, "message": "no"})
            text = body["message"]["text"]
            if not 1 <= len(text) <= 2000:
                return httpx.Response(200, json={"error": -201, "message": "length"})
            self.sent.append((request.headers["access_token"], body["recipient"]["user_id"], text))
            return httpx.Response(
                200,
                json={
                    "error": 0,
                    "message": "Success",
                    "data": {"message_id": f"om{len(self.sent)}"},
                },
            )
        return httpx.Response(404)


@dataclass
class FakeChatwootApi:
    """An account with API inboxes: contacts, conversations, messages, labels, status."""

    inboxes: dict[int, dict[str, Any]] = field(default_factory=dict)
    contacts: dict[int, dict[str, Any]] = field(default_factory=dict)
    conversations: dict[int, dict[str, Any]] = field(default_factory=dict)
    messages: list[dict[str, Any]] = field(default_factory=list)
    bots: dict[int, int] = field(default_factory=dict)
    linked: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    made: int = 0
    fail_messages: bool = False
    fail_listing: bool = False
    token: str = CHATWOOT_TOKEN

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("api_access_token") != self.token:
            return httpx.Response(401, json={"error": "Invalid Access Token"})
        path = request.url.path.removeprefix(f"/api/v1/accounts/{ACCOUNT}")
        method = request.method
        if (method, path) == ("POST", "/inboxes"):
            body = _json(request)
            inbox_id = 10 + len(self.inboxes)
            self.inboxes[inbox_id] = {"id": inbox_id, **body}
            return httpx.Response(200, json={"id": inbox_id, "channel_type": "Channel::Api"})
        parts = path.strip("/").split("/")
        if parts[0] == "inboxes" and parts[-1] == "set_agent_bot":
            self.bots[int(parts[1])] = _json(request)["agent_bot"]
            return httpx.Response(200)
        if (method, path) == ("POST", "/contacts"):
            body = _json(request)
            if any(c["identifier"] == body["identifier"] for c in self.contacts.values()):
                return httpx.Response(422, json={"message": "Identifier has already been taken"})
            contact_id = 500 + len(self.contacts)
            self.contacts[contact_id] = body
            self.linked[contact_id] = [self._link(contact_id, body["inbox_id"])]
            return httpx.Response(
                200,
                json={
                    "payload": {
                        "contact": {"id": contact_id, "contact_inboxes": self.linked[contact_id]}
                    }
                },
            )
        if (method, path) == ("GET", "/contacts/search"):
            wanted = request.url.params["q"]
            found = [
                {"id": cid, "identifier": c["identifier"], "contact_inboxes": self.linked[cid]}
                for cid, c in self.contacts.items()
                if c["identifier"] == wanted
            ]
            return httpx.Response(200, json={"payload": found})
        if parts[0] == "contacts" and parts[-1] == "contact_inboxes":
            contact_id = int(parts[1])
            link = self._link(contact_id, _json(request)["inbox_id"])
            self.linked[contact_id].append(link)
            return httpx.Response(200, json=link)
        if (method, path) == ("POST", "/conversations"):
            body = _json(request)
            self.made += 1
            conversation_id = 39 + self.made
            self.conversations[conversation_id] = {
                **body,
                "id": conversation_id,
                "status": "pending",
                "labels": [],
            }
            return httpx.Response(200, json={"id": conversation_id})
        if parts[0] == "conversations":
            if int(parts[1]) not in self.conversations:
                return httpx.Response(404, json={"error": "Resource could not be found"})
            conversation = self.conversations[int(parts[1])]
            if parts[2] == "messages":
                if self.fail_messages:
                    return httpx.Response(500)
                if method == "GET":
                    if self.fail_listing:
                        return httpx.Response(500)
                    return self._listing(conversation, request.url.params.get("before"))
                return self._message(request, conversation)
            if parts[2] == "labels" and method == "GET":
                return httpx.Response(200, json={"payload": conversation["labels"]})
            if parts[2] == "labels":
                conversation["labels"] = _json(request)["labels"]
                return httpx.Response(200, json={"payload": conversation["labels"]})
            if parts[2] == "toggle_status":
                conversation["status"] = _json(request)["status"]
                return httpx.Response(200, json={"payload": {"success": True}})
        return httpx.Response(404)

    @staticmethod
    def _link(contact_id: int, inbox_id: int) -> dict[str, Any]:
        return {"source_id": f"src-{contact_id}-{inbox_id}", "inbox": {"id": inbox_id}}

    def _listing(self, conversation: dict[str, Any], before: str | None) -> httpx.Response:
        """Chatwoot's message list: integer ``message_type``, a nested sender, 20 at most.

        With ``before`` it is the 20 messages just under that id, else the latest 20.
        """
        payload = [
            {
                "id": m["id"],
                "content": m["content"],
                "message_type": 0 if m["message_type"] == "incoming" else 1,
                "private": m.get("private", False),
                "content_attributes": m.get("content_attributes", {}),
                "sender": {"id": 3, "type": m["sender_type"]},
                "attachments": [
                    {"data_url": f"https://files.test/{n}"} for n in m.get("files", [])
                ],
            }
            for m in self.messages
            if m["conversation_id"] == conversation["id"]
            and (before is None or m["id"] < int(before))
        ][-20:]
        return httpx.Response(200, json={"payload": payload})

    def add_reply(
        self,
        conversation_id: int,
        text: str,
        *,
        sender: str = "user",
        private: bool = False,
        incoming: bool = False,
        attributes: dict[str, Any] | None = None,
        files: list[str] | None = None,
    ) -> dict[str, Any]:
        """A message a person or the assistant's bot wrote in Chatwoot itself."""
        message = {
            "id": 1000 + len(self.messages),
            "conversation_id": conversation_id,
            "content": text,
            "message_type": "incoming" if incoming else "outgoing",
            "private": private,
            "content_attributes": attributes or {},
            "sender_type": sender,
            "files": files or [],
        }
        self.messages.append(message)
        return message

    def delete_conversation(self, conversation_id: int) -> None:
        """Chatwoot's administrator deleting a conversation."""
        del self.conversations[conversation_id]

    def _message(self, request: httpx.Request, conversation: dict[str, Any]) -> httpx.Response:
        if request.headers.get("content-type", "").startswith("multipart/"):
            fields, files = _multipart(request)
            body: dict[str, Any] = {
                "content": fields["content"],
                "message_type": fields["message_type"],
                "private": fields["private"] == "true",
                "content_attributes": json.loads(fields["content_attributes"]),
                "files": files,
            }
        else:
            body = _json(request)
        message = {
            "id": 1000 + len(self.messages),
            "conversation_id": conversation["id"],
            "sender_type": "contact" if body["message_type"] == "incoming" else "user",
            **body,
        }
        self.messages.append(message)
        return httpx.Response(200, json={"id": message["id"]})

    def webhook(
        self, inbox_id: int, message: dict[str, Any], *, sender: str | None = None
    ) -> dict[str, Any]:
        """What Chatwoot's inbox webhook sends for a message in a conversation of this inbox."""
        return {
            "event": "message_created",
            "id": message["id"],
            "content": message["content"],
            "message_type": message["message_type"],
            "private": message.get("private", False),
            "content_attributes": message.get("content_attributes", {}),
            "sender": {"id": 3, "type": sender or message.get("sender_type", "user")},
            "attachments": [],
            "conversation": {"id": message["conversation_id"], "inbox_id": inbox_id},
            "inbox": {"id": inbox_id},
        }


@dataclass
class FakeWorld:
    """Every host the relay talks to, over one transport."""

    bot: FakeBotPlatform = field(default_factory=FakeBotPlatform)
    openapi: FakeOpenApi = field(default_factory=FakeOpenApi)
    chatwoot: FakeChatwootApi = field(default_factory=FakeChatwootApi)
    files: dict[str, tuple[bytes, str]] = field(default_factory=dict)
    fetched: list[str] = field(default_factory=list)

    def handle(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "bot-api.zaloplatforms.com":
            return self.bot.handle(request)
        if host == "openapi.zalo.me" or host == "oauth.zaloapp.com":
            return self.openapi.handle(request)
        if host == "chatwoot.test":
            return self.chatwoot.handle(request)
        self.fetched.append(str(request.url))
        if str(request.url) in self.files:
            data, kind = self.files[str(request.url)]
            return httpx.Response(200, content=data, headers={"content-type": kind})
        return httpx.Response(404)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))
