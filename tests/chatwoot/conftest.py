"""Fixtures for the Chatwoot connection: a fake Chatwoot and the real service over it."""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from inbox_core.chatwoot.app import ServiceParts, build_service, default_handlers
from inbox_core.chatwoot.host_steps import HostSteps
from inbox_core.chatwoot.model_console import ParameterStore
from inbox_core.chatwoot.service import create_app
from inbox_core.chatwoot.settings import ChatwootSettings
from inbox_core.chatwoot.webhook import signature_for
from inbox_core.config import ClientConfig, load_config
from inbox_core.crypto import generate_key_entry
from inbox_core.handlers import Generator
from inbox_core.knowledge.hybrid import Embedder
from inbox_core.pipeline import InMemoryAuditSink
from inbox_core.suggestions import Suggester
from inbox_core.triage import TriageClassifier
from tests.chatwoot.fake import ACCOUNT, BOT_TOKEN, FakeChatwoot
from tests.helpers import track

CHATWOOT_ORIGIN = "http://127.0.0.1:3910"
PUBLIC_ORIGIN = "http://127.0.0.1:3912"
BOT_SECRET = "example-bot-secret"
PATH_TOKEN = "p" * 32
TAB_SECRET = "t" * 40


def settings(tmp_path: Path, **changes: Any) -> ChatwootSettings:
    values: dict[str, Any] = {
        "chatwoot_url": "http://chatwoot.test",
        "chatwoot_origin": CHATWOOT_ORIGIN,
        "public_origin": PUBLIC_ORIGIN,
        "account_id": ACCOUNT,
        "bot_token": BOT_TOKEN,
        "bot_secret": BOT_SECRET,
        "webhook_path_token": PATH_TOKEN,
        "tab_secret": TAB_SECRET,
        "database_url": f"sqlite:///{tmp_path / 'service.db'}",
        "encryption_keys": generate_key_entry("k1"),
        "assignee_id": 5,
    }
    values.update(changes)
    return ChatwootSettings(**values)


class Clock:
    """Wall-clock seconds that a test can move forward."""

    def __init__(self) -> None:
        self.offset = 0.0

    def __call__(self) -> float:
        return time.time() + self.offset


@dataclass
class Stack:
    """The service under test, the fake Chatwoot behind it, and what it recorded."""

    chatwoot: FakeChatwoot
    parts: ServiceParts
    client: TestClient
    audit: InMemoryAuditSink
    clock: Clock
    slept: list[float] = field(default_factory=list)
    deliveries: int = 0

    def webhook(
        self,
        payload: dict[str, Any],
        *,
        secret: str = BOT_SECRET,
        timestamp: int | None = None,
        path_token: str = PATH_TOKEN,
        delivery: str | None = None,
        raw: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        body = raw if raw is not None else json.dumps(payload).encode()
        # Chatwoot signs with its own clock, which moves with the service's here.
        stamp = str(int(self.clock()) if timestamp is None else timestamp)
        self.deliveries += 1
        sent = {
            "Content-Type": "application/json",
            "X-Chatwoot-Timestamp": stamp,
            "X-Chatwoot-Signature": signature_for(secret, stamp, body),
            "X-Chatwoot-Delivery": delivery or f"delivery-{self.deliveries}-{secrets.token_hex(4)}",
        }
        sent.update(headers or {})
        return self.client.post(f"/chatwoot/webhook/{path_token}", content=body, headers=sent)

    def visitor_says(self, conversation_id: int, message_id: int, text: str) -> Any:
        if conversation_id not in self.chatwoot.conversations:
            self.chatwoot.conversation(conversation_id)
        self.chatwoot.message(message_id, conversation_id, text)
        found = self.chatwoot.conversations[conversation_id]
        return self.webhook(
            message_payload(
                conversation_id,
                message_id,
                text,
                inbox=found["inbox_id"],
                channel=found["channel"],
                attributes=found.get("additional_attributes"),
            )
        )


def message_payload(
    conversation_id: int,
    message_id: int,
    text: str,
    *,
    message_type: str = "incoming",
    private: bool = False,
    sender_type: str | None = None,
    event: str = "message_created",
    account: int = ACCOUNT,
    attachments: int = 0,
    inbox: int = 1,
    channel: str = "Channel::WebWidget",
    attributes: dict[str, Any] | None = None,
    file_type: str = "image",
) -> dict[str, Any]:
    sender: dict[str, Any] = {"id": 50, "name": "Visitor"}
    if sender_type is not None:
        sender["type"] = sender_type
    payload: dict[str, Any] = {
        "event": event,
        "id": message_id,
        "content": text,
        "message_type": message_type,
        "private": private,
        "account": {"id": account, "name": "Example"},
        # Conversations::EventDataPresenter#push_data names the inbox and its channel type.
        "conversation": {
            "id": conversation_id,
            "inbox_id": inbox,
            "channel": channel,
            "status": "pending",
            # Conversation#webhook_data carries the conversation's attributes.
            "additional_attributes": attributes or {},
        },
        "sender": sender,
    }
    if attachments:
        # Chatwoot's Message#webhook_data adds the list only when there are some.
        payload["attachments"] = [
            {"id": n, "message_id": message_id, "file_type": file_type} for n in range(attachments)
        ]
    return payload


def resolved_payload(conversation_id: int, *, account: int = ACCOUNT) -> dict[str, Any]:
    """``conversation_resolved``, as ``AgentBotListener`` sends it.

    The body is ``Conversation#webhook_data``: the conversation itself, whose
    ``id`` is the display id, with the account beside it.
    """
    return {
        "event": "conversation_resolved",
        "id": conversation_id,
        "inbox_id": 1,
        "status": "resolved",
        "account": {"id": account, "name": "Example"},
        "messages": [],
        "meta": {"sender": {"id": 50, "name": "Visitor"}},
    }


def echo_payload(conversation_id: int, message_id: int, text: str = "x") -> dict[str, Any]:
    """A reply staff typed in Meta Business Suite or the Facebook app, as Chatwoot sends it.

    ``Messages::Facebook::MessageBuilder`` records the echo as outgoing with no
    sender and ``content_attributes.external_echo``; ``Message#webhook_data``
    then has ``"sender": null``.
    """
    payload = message_payload(conversation_id, message_id, text, message_type="outgoing")
    payload["sender"] = None
    payload["content_attributes"] = {"external_echo": True, "in_reply_to_external_id": None}
    return payload


def showing_sources(tmp_path: Path) -> Path:
    """The worked example's configuration with ``delivery.show_sources`` turned on."""
    from inbox_core.examples.demo import EXAMPLE_DIR

    text = (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
    assert "\n# show_sources = true\n" in text
    path = tmp_path / "client-showing-sources.toml"
    path.write_text(text.replace("\n# show_sources = true\n", "\nshow_sources = true\n", 1))
    return path


def build_stack(
    tmp_path: Path,
    *,
    mode: str = "auto",
    env: dict[str, str] | None = None,
    generator: Generator | None = None,
    config: ClientConfig | None = None,
    classifier: TriageClassifier | None = None,
    parameter_store: ParameterStore | None = None,
    host_steps: HostSteps | None = None,
    suggester: Suggester | None = None,
    suggestions: bool | None = None,
    embedder: Embedder | None = None,
    **changes: Any,
) -> Stack:
    """The service over a fake Chatwoot, with the example's keyword classifier.

    ``generator`` replaces the extractive stand-in behind grounded answers,
    for the configuration ``env`` names (the worked example's by default).
    """
    if suggestions is None:
        suggestions = suggester is not None
    if suggestions and config is None:
        # The client's own switch, as a deployment sets it in client.toml.
        from inbox_core.examples.demo import EXAMPLE_DIR

        source = Path((env or {}).get("INBOX_CORE_CONFIG") or EXAMPLE_DIR / "client.toml")
        switched = tmp_path / "client-with-suggestions.toml"
        switched.write_text(
            source.read_text(encoding="utf-8") + "\n[suggestions]\nenabled = true\n",
            encoding="utf-8",
        )
        env = {**(env or {}), "INBOX_CORE_CONFIG": str(switched)}
    audit = InMemoryAuditSink()
    slept: list[float] = []
    clock = Clock()
    # One clock for both sides, so moving it ages Chatwoot's messages too.
    chatwoot = FakeChatwoot(clock=clock)

    def submit(work: Callable[[], None]) -> None:
        work()

    wiring: dict[str, Any] = {}
    if classifier is not None:
        wiring["classifier"] = classifier
    if config is not None:
        from inbox_core.examples.demo import example_retriever
        from inbox_core.handlers import ExtractiveGenerator

        wiring["config"] = config
        wiring["handlers"] = default_handlers(
            config, example_retriever(), generator or ExtractiveGenerator()
        )
    elif generator is not None:
        from inbox_core.examples.demo import EXAMPLE_DIR, example_retriever

        path = (env or {}).get("INBOX_CORE_CONFIG") or EXAMPLE_DIR / "client.toml"
        config = load_config(path)
        wiring = {
            "config": config,
            "handlers": default_handlers(config, example_retriever(), generator),
        }
    parts = build_service(
        settings(tmp_path, **changes),
        env={"INBOX_CORE_CLASSIFIER": "example-keywords", "INBOX_CORE_MODE": mode, **(env or {})},
        audit=audit,
        transport=chatwoot.transport(),
        submit=submit,
        sleep=slept.append,
        clock=clock,
        parameter_store=parameter_store,
        host_steps=host_steps,
        suggester=suggester,
        embedder=embedder,
        **wiring,
    )
    track(parts.store)
    client = TestClient(create_app(parts.service), base_url=PUBLIC_ORIGIN)
    return Stack(chatwoot, parts, client, audit, clock, slept)


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    built = build_stack(tmp_path)
    yield built
    built.parts.store.close()


@pytest.fixture
def draft_stack(tmp_path: Path) -> Iterator[Stack]:
    built = build_stack(tmp_path, mode="draft")
    yield built
    built.parts.store.close()
