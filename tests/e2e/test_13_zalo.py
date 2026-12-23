"""Zalo through the relay and the real local stack, with a stand-in for Zalo.

Zalo's two APIs are the only part replaced (``tests/zalo/fakes.py``). The
relay runs in this process behind a real HTTP server that Chatwoot reaches
over the compose network's gateway; Chatwoot, its API inbox, its webhooks and
the inbox-core service are all the stack's own. A customer's Zalo message is
posted to the relay's webhook exactly as Zalo would; the assistant's answer
and a person's reply are read from what the fake Zalo was asked to send.

What only the live test in docs/zalo.md can show: Zalo's real payloads, that
Zalo accepts the replies, and the real token exchange.
"""

from __future__ import annotations

import socket
import subprocess
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
import uvicorn
from sqlalchemy import create_engine

from inbox_core.crypto import generate_key_entry, parse_keys
from inbox_core.zalo.app import create_app
from inbox_core.zalo.relay import OaApp, Relay
from inbox_core.zalo.store import ZaloStore, create_schema
from tests.e2e.stack import CHATWOOT, PROJECT, Agent, audit_for, stack, until
from tests.zalo.fakes import (
    APP_ID,
    APP_SECRET,
    BOT_TOKEN,
    OA_ID,
    OA_SECRET,
    FakeWorld,
    oa_signature,
)

MODE = "auto"
pytestmark = pytest.mark.usefixtures("mode")
ADMIN = "z" * 40
# The stack keeps its per-sender caps between runs, so each run's customers are new people.
RUN = uuid.uuid4().hex[:8]


class Hybrid(httpx.BaseTransport):
    """Zalo's hosts go to the fake; everything else (Chatwoot) goes over the network."""

    def __init__(self, world: FakeWorld) -> None:
        self._world = world
        self._real = httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if (
            request.url.host
            in (
                "bot-api.zaloplatforms.com",
                "openapi.zalo.me",
                "oauth.zaloapp.com",
            )
            or str(request.url) in self._world.files
        ):
            return self._world.handle(request)
        return self._real.handle_request(request)


def gateway() -> str:
    """The address the stack's containers reach this machine at."""
    system = subprocess.run(
        ["docker", "info", "--format", "{{.OperatingSystem}}"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    if "Docker Desktop" in system.stdout:
        # The daemon runs in its own VM, where the network's gateway is not this machine.
        return "host.docker.internal"
    found = subprocess.run(  # noqa: S603 - docker, the stack's own network
        [  # noqa: S607
            "docker",
            "network",
            "inspect",
            f"{PROJECT}_default",
            "-f",
            "{{(index .IPAM.Config 0).Gateway}}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    address = found.stdout.strip()
    if found.returncode != 0 or not address:
        pytest.skip("cannot find the stack network's gateway")
    return address


@pytest.fixture(scope="module")
def world() -> FakeWorld:
    return FakeWorld()


@pytest.fixture(scope="module")
def relay(
    world: FakeWorld, tokens: dict[str, str], account: int, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Relay]:
    with socket.socket() as probe:
        probe.bind(("0.0.0.0", 0))  # noqa: S104 - the stack's containers must reach it
        port = probe.getsockname()[1]
    folder: Path = tmp_path_factory.mktemp("zalo")
    engine = create_engine(f"sqlite:///{folder / 'relay.db'}")
    create_schema(engine)
    store = ZaloStore(engine, parse_keys(generate_key_entry("k1")))
    made = Relay(
        store,
        chatwoot_url=CHATWOOT,
        public_origin=f"http://{gateway()}:{port}",
        http=httpx.Client(transport=Hybrid(world)),
        oa_app=OaApp(APP_ID, APP_SECRET, OA_SECRET),
    )
    server = uvicorn.Server(
        uvicorn.Config(create_app(made, ADMIN), host="0.0.0.0", port=port, log_level="warning")  # noqa: S104
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    until(lambda: server.started, timeout=15)
    yield made
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture(scope="module")
def bot_secret(relay: Relay, world: FakeWorld, tokens: dict[str, str], account: int) -> str:
    bots = httpx.get(
        f"{CHATWOOT}/api/v1/accounts/{account}/agent_bots",
        headers={"api_access_token": tokens["CHATWOOT_ADMIN_TOKEN"]},
        timeout=20,
    ).json()
    relay.add_bot_client(
        "brambleford",
        account_id=account,
        chatwoot_token=tokens["CHATWOOT_ADMIN_TOKEN"],
        bot_token=BOT_TOKEN,
        agent_bot_id=bots[0]["id"],
    )
    return world.bot.webhook["secret_token"]


def customer_says(
    relay: Relay,
    secret: str,
    user: str,
    mid: str,
    text: str,
    *,
    event: str = "message.text.received",
    **extra: str,
) -> None:
    body: dict[str, Any] = {
        "event_name": event,
        "message": {
            "message_id": mid,
            "date": 1,
            "from": {"id": user, "display_name": "Example Customer", "is_bot": False},
            "chat": {"id": user, "chat_type": "PRIVATE"},
            "text": text,
            **extra,
        },
    }
    response = httpx.post(
        # Zalo reaches the relay by its public address; this test reaches the same server
        # on this machine, since only the stack's containers need the gateway address.
        local_address(relay.bot_webhook_url("brambleford")),
        headers={"X-Bot-Api-Secret-Token": secret},
        json=body,
        timeout=10,
    )
    response.raise_for_status()


def local_address(url: str) -> str:
    parts = urlsplit(url)
    return parts._replace(scheme="http", netloc=f"127.0.0.1:{parts.port}").geturl()


def conversation_of(admin: Agent, user: str, client: str = "brambleford") -> int:
    def found() -> int | None:
        for item in admin.call("GET", "/conversations?status=all").json()["data"]["payload"]:
            if item["meta"]["sender"].get("identifier") == f"zalo:{client}:{user}":
                return int(item["id"])
        return None

    return until(found, timeout=20)


def test_a_zalo_question_is_answered_in_zalo(
    relay: Relay, world: FakeWorld, bot_secret: str, admin: Agent
) -> None:
    customer_says(relay, bot_secret, f"u-100-{RUN}", f"m-100-{RUN}", "What are your opening hours?")
    conversation_id = conversation_of(admin, f"u-100-{RUN}")
    sent = until(
        lambda: [t for chat, t in world.bot.sent if chat == f"u-100-{RUN}"] or None, timeout=45
    )
    assert "Wednesdays from 5pm to 8pm" in sent[0]
    record = until(lambda: audit_for(conversation_id), timeout=10)[-1]
    assert record["decision"] == "answered"


def test_a_persons_reply_in_chatwoot_reaches_the_customer_and_stops_the_assistant(
    relay: Relay, world: FakeWorld, bot_secret: str, admin: Agent
) -> None:
    customer_says(relay, bot_secret, f"u-200-{RUN}", f"m-200-{RUN}", "Can I donate a drill?")
    conversation_id = conversation_of(admin, f"u-200-{RUN}")
    until(lambda: [t for chat, t in world.bot.sent if chat == f"u-200-{RUN}"] or None, timeout=45)
    admin.reply(conversation_id, "Yes please, bring it on Wednesday.")
    until(
        lambda: (
            "Yes please, bring it on Wednesday."
            in [t for chat, t in world.bot.sent if chat == f"u-200-{RUN}"]
            or None
        ),
        timeout=20,
    )
    answers = [t for chat, t in world.bot.sent if chat == f"u-200-{RUN}"]
    audited = len(audit_for(conversation_id))
    customer_says(relay, bot_secret, f"u-200-{RUN}", f"m-201-{RUN}", "And a saw?")
    # The service has looked at the second question once it audits it; the person has the
    # conversation, so that look must not end in an answer sent to Zalo.
    records = until(
        lambda: audit_for(conversation_id) if len(audit_for(conversation_id)) > audited else None,
        timeout=45,
    )
    assert records[-1]["decision"] != "answered"
    assert [t for chat, t in world.bot.sent if chat == f"u-200-{RUN}"] == answers


def test_a_used_up_quota_hands_the_conversation_to_a_person(
    relay: Relay, world: FakeWorld, bot_secret: str, admin: Agent
) -> None:
    world.bot.quota_left = 0
    try:
        customer_says(
            relay, bot_secret, f"u-300-{RUN}", f"m-300-{RUN}", "What are your opening hours?"
        )
        conversation_id = conversation_of(admin, f"u-300-{RUN}")

        def handed() -> dict[str, Any] | None:
            found = admin.conversation(conversation_id)
            return found if "handoff" in found["labels"] and found["status"] == "open" else None

        until(handed, timeout=45)
        # The note is the last of the hand-off's three steps.
        until(
            lambda: any(
                "monthly message quota" in m["content"]
                for m in admin.messages(conversation_id)
                if m["private"]
            ),
            timeout=20,
        )
    finally:
        world.bot.quota_left = None


def test_a_client_can_set_the_delivery_mode_of_the_zalo_kind_alone(
    relay: Relay, world: FakeWorld, bot_secret: str, admin: Agent
) -> None:
    user = f"u-400-{RUN}"
    stack("mode", "auto", "zalo=draft")
    try:
        customer_says(relay, bot_secret, user, f"m-400-{RUN}", "What are your opening hours?")
        conversation_id = conversation_of(admin, user)
        record = until(lambda: audit_for(conversation_id), timeout=45)[-1]
        assert (record["decision"], record["mode"], record["mode_from"]) == (
            "answer_held",
            "draft",
            "override channel zalo",
        )
        assert [t for chat, t in world.bot.sent if chat == user] == []
    finally:
        stack("mode", "auto")


def test_a_photo_reaches_a_person_and_the_assistant_does_not_answer_its_placeholder(
    relay: Relay, world: FakeWorld, bot_secret: str, admin: Agent
) -> None:
    user = f"u-500-{RUN}"
    url = f"https://f1.zdn.vn/e2e/{RUN}/photo.jpg"
    world.files[url] = (b"\xff\xd8jpeg", "image/jpeg")
    customer_says(
        relay, bot_secret, user, f"m-500-{RUN}", "", event="message.image.received", photo_url=url
    )
    conversation_id = conversation_of(admin, user)
    record = until(lambda: audit_for(conversation_id), timeout=45)[-1]
    # An unmarked "[Image]" placeholder would be read as a question and answered.
    assert (record["decision"], record["reason"]) == ("handed_off", "attachment with no text")
    # The customer gets the client's fixed holding message and no answer to the placeholder.
    (holding,) = until(
        lambda: [t for chat, t in world.bot.sent if chat == user] or None, timeout=30
    )
    assert holding.startswith("Thanks for writing to the Brambleford Tool Library.")
    assert [t for chat, t in world.bot.sent if chat == user] == [holding]
    attached = [m for m in admin.messages(conversation_id) if m.get("attachments")]
    assert attached, "the photo itself is in the conversation for the person"


def signed_oa_event(relay: Relay, name: str, user: str, mid: str, text: str) -> None:
    import json
    import time

    stamp = str(int(time.time() * 1000))
    body = {
        "app_id": APP_ID,
        "event_name": name,
        "timestamp": stamp,
        "sender": {"id": user if name.startswith("user_") else OA_ID},
        "recipient": {"id": OA_ID if name.startswith("user_") else user},
        "message": {"msg_id": mid, "text": text},
    }
    raw = json.dumps(body)
    origin = local_address(relay.bot_webhook_url("x")).rsplit("/zalo/", 1)[0]
    httpx.post(
        f"{origin}/zalo/oa/webhook",
        content=raw,
        headers={
            "X-ZEvent-Signature": oa_signature(raw, stamp),
            "Content-Type": "application/json",
        },
        timeout=10,
    ).raise_for_status()


@pytest.fixture(scope="module")
def oa_ready(relay: Relay, world: FakeWorld, tokens: dict[str, str], account: int) -> None:
    from urllib.parse import parse_qs

    bots = httpx.get(
        f"{CHATWOOT}/api/v1/accounts/{account}/agent_bots",
        headers={"api_access_token": tokens["CHATWOOT_ADMIN_TOKEN"]},
        timeout=20,
    ).json()
    url = relay.start_oa_client(
        "riverside",
        account_id=account,
        chatwoot_token=tokens["CHATWOOT_ADMIN_TOKEN"],
        agent_bot_id=bots[0]["id"],
    )
    query = parse_qs(urlsplit(url).query)
    world.openapi.challenges["riverside"] = query["code_challenge"][0]
    relay.finish_oa("good-code", query["state"][0])


def test_the_official_account_route_answers_once_and_a_reply_typed_in_the_zalo_app_is_not_sent_back(
    relay: Relay, world: FakeWorld, oa_ready: None, admin: Agent
) -> None:
    user = f"o-600-{RUN}"
    signed_oa_event(relay, "user_send_text", user, f"om-600-{RUN}", "What are your opening hours?")
    conversation_id = conversation_of(admin, user, "riverside")

    def to_user() -> list[str]:
        return [t for _, u, t in world.openapi.sent if u == user]

    (answer,) = until(lambda: to_user() or None, timeout=45)
    first = until(lambda: audit_for(conversation_id) or None, timeout=30)[0]
    assert first["decision"] == "answered"
    admin.reply(conversation_id, "Yes please, bring it on Wednesday.")
    until(lambda: "Yes please, bring it on Wednesday." in to_user() or None, timeout=20)
    # Zalo echoes both the relay's own reply and a reply typed in the Zalo app.
    sent_id = f"om{len(world.openapi.sent)}"
    signed_oa_event(relay, "oa_send_text", user, sent_id, "Yes please, bring it on Wednesday.")
    signed_oa_event(relay, "oa_send_text", user, f"typed-{RUN}", "Typed in the Zalo app")
    until(
        lambda: (
            any(m["content"] == "Typed in the Zalo app" for m in admin.messages(conversation_id))
            or None
        ),
        timeout=30,
    )
    until(lambda: audit_for(conversation_id) or None, timeout=10)
    answers = to_user()
    # The typed reply is in Chatwoot for staff but is never sent back, and the relay's own
    # reply is not posted a second time.
    assert answers == [answer, "Yes please, bring it on Wednesday."]
    assert "Typed in the Zalo app" not in answers
    assert [m["content"] for m in admin.messages(conversation_id)].count(
        "Yes please, bring it on Wednesday."
    ) == 1
    before = len(to_user())
    audited = len(audit_for(conversation_id))
    signed_oa_event(relay, "user_send_text", user, f"om-601-{RUN}", "And a saw?")
    records = until(
        lambda: audit_for(conversation_id) if len(audit_for(conversation_id)) > audited else None,
        timeout=45,
    )
    assert records[-1]["decision"] != "answered"
    assert len(to_user()) == before
