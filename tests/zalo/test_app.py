"""The relay's web layer: what Zalo and Chatwoot see on the wire, and who may administer."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from inbox_core.crypto import generate_key_entry
from inbox_core.zalo.app import SettingsError, ZaloSettings, create_app
from inbox_core.zalo.relay import Relay
from tests.zalo.conftest import Clock
from tests.zalo.fakes import (
    ACCOUNT,
    APP_ID,
    APP_SECRET,
    BOT_TOKEN,
    CHATWOOT_TOKEN,
    OA_ID,
    OA_SECRET,
    FakeWorld,
    oa_signature,
)
from tests.zalo.test_relay import STAMP, hook_of, reply_payload

ADMIN = "a" * 40
AUTH = {"Authorization": f"Bearer {ADMIN}"}


@pytest.fixture
def web(relay: Relay) -> Iterator[TestClient]:
    app = create_app(relay, ADMIN, start_worker=False, submit=lambda work: work())
    with TestClient(app) as client:
        yield client


def add_bot(web: TestClient) -> Any:
    return web.post(
        "/admin/clients/bot",
        headers=AUTH,
        json={
            "name": "alpine",
            "account_id": ACCOUNT,
            "chatwoot_token": CHATWOOT_TOKEN,
            "bot_token": BOT_TOKEN,
            "agent_bot_id": 3,
        },
    )


class TestJoiningAtRunTime:
    def test_the_administrator_adds_a_bot_client_and_zalo_gets_its_webhook(
        self, web: TestClient, world: FakeWorld
    ) -> None:
        response = add_bot(web)
        assert (response.status_code, response.json()) == (
            200,
            {"client": "alpine", "status": "active"},
        )
        assert world.bot.webhook["url"].endswith("/zalo/bot/alpine")
        assert web.get("/admin/clients", headers=AUTH).json()["clients"] == [
            {"name": "alpine", "route": "bot", "status": "active", "inbox_id": 10}
        ]

    def test_nothing_in_admin_works_without_the_token(self, web: TestClient) -> None:
        body = {"name": "x", "account_id": 1, "chatwoot_token": "t", "bot_token": "b"}
        assert web.post("/admin/clients/bot", json=body).status_code == 403
        assert (
            web.post(
                "/admin/clients/bot", json=body, headers={"Authorization": "Bearer no"}
            ).status_code
            == 403
        )
        assert web.get("/admin/clients").status_code == 403
        assert web.post("/admin/clients/alpine/pause").status_code == 403
        assert web.post("/admin/clients/alpine/approval").status_code == 403

    def test_a_bad_bot_token_is_a_plain_400_that_does_not_echo_it(self, web: TestClient) -> None:
        response = web.post(
            "/admin/clients/bot",
            headers=AUTH,
            json={
                "name": "x",
                "account_id": ACCOUNT,
                "chatwoot_token": "t",
                "bot_token": "leaky-token",
            },
        )
        assert response.status_code == 400
        assert "leaky-token" not in response.text

    def test_pausing_stops_a_client_and_resuming_restarts_it(
        self, web: TestClient, world: FakeWorld
    ) -> None:
        add_bot(web)
        secret = world.bot.webhook["secret_token"]
        headers = {"X-Bot-Api-Secret-Token": secret}
        assert web.post("/admin/clients/alpine/pause", headers=AUTH).json()["status"] == "paused"
        assert web.post("/zalo/bot/alpine", headers=headers, json={}).status_code == 403
        web.post("/admin/clients/alpine/resume", headers=AUTH)
        assert web.post("/zalo/bot/alpine", headers=headers, json={}).status_code == 200
        assert web.post("/admin/clients/ghost/pause", headers=AUTH).status_code == 404


class TestTheBotWebhook:
    def message(self) -> dict[str, Any]:
        return {
            "event_name": "message.text.received",
            "message": {
                "message_id": "m-1",
                "date": 1,
                "from": {"id": "u-1", "display_name": "Lan", "is_bot": False},
                "chat": {"id": "u-1", "chat_type": "PRIVATE"},
                "text": "Xin chào",
            },
        }

    def test_it_answers_at_once_and_the_message_reaches_chatwoot_from_the_queue(
        self, web: TestClient, world: FakeWorld, relay: Relay
    ) -> None:
        add_bot(web)
        calls_before = len(world.fetched)
        headers = {"X-Bot-Api-Secret-Token": world.bot.webhook["secret_token"]}
        response = web.post("/zalo/bot/alpine", headers=headers, json=self.message())
        assert (response.status_code, response.json()) == (200, {"message": "Success"})
        assert world.chatwoot.messages == []
        relay.drain()
        assert [m["content"] for m in world.chatwoot.messages] == ["Xin chào"]
        assert len(world.fetched) == calls_before

    def test_a_wrong_secret_or_an_unknown_client_looks_the_same(
        self, web: TestClient, world: FakeWorld
    ) -> None:
        add_bot(web)
        wrong = web.post(
            "/zalo/bot/alpine", headers={"X-Bot-Api-Secret-Token": "no"}, json=self.message()
        )
        unknown = web.post(
            "/zalo/bot/ghost", headers={"X-Bot-Api-Secret-Token": "no"}, json=self.message()
        )
        assert (wrong.status_code, wrong.json()) == (unknown.status_code, unknown.json())
        assert wrong.status_code == 403

    def test_a_body_that_is_not_a_json_object_is_refused(
        self, web: TestClient, world: FakeWorld
    ) -> None:
        add_bot(web)
        headers = {"X-Bot-Api-Secret-Token": world.bot.webhook["secret_token"]}
        assert web.post("/zalo/bot/alpine", headers=headers, content=b"[1]").status_code == 403
        assert web.post("/zalo/bot/alpine", headers=headers, content=b"{bad").status_code == 403

    def test_responses_are_never_cached_and_say_so(self, web: TestClient) -> None:
        assert web.get("/healthz").headers["cache-control"] == "no-store"


class TestHealthAndGivenUpMessages:
    def test_a_healthy_relay_answers_200(self, web: TestClient) -> None:
        add_bot(web)
        response = web.get("/healthz")
        assert (response.status_code, response.json()["ok"]) == (200, True)

    def test_a_client_waiting_for_its_webhook_makes_the_relay_unhealthy_until_resumed(
        self, web: TestClient, world: FakeWorld
    ) -> None:
        world.bot.refuse_set_webhook = True
        assert add_bot(web).status_code == 400
        sick = web.get("/healthz")
        assert (sick.status_code, sick.json()["needs_attention"]) == (503, 1)
        assert web.post("/admin/clients/alpine/resume", headers=AUTH).status_code == 400
        world.bot.refuse_set_webhook = False
        resumed = web.post("/admin/clients/alpine/resume", headers=AUTH)
        assert resumed.json() == {"client": "alpine", "status": "active"}
        assert web.get("/healthz").status_code == 200

    def test_a_message_that_gave_up_is_reported_and_retried_on_the_administrators_word(
        self, web: TestClient, world: FakeWorld, relay: Relay, clock: Clock
    ) -> None:
        add_bot(web)
        world.chatwoot.fail_messages = True
        headers = {"X-Bot-Api-Secret-Token": world.bot.webhook["secret_token"]}
        message = {
            "message_id": "m-1",
            "date": 1,
            "from": {"id": "u-1", "display_name": "Lan", "is_bot": False},
            "chat": {"id": "u-1", "chat_type": "PRIVATE"},
            "text": "Chào",
        }
        body = {"event_name": "message.text.received", "message": message}
        assert web.post("/zalo/bot/alpine", headers=headers, json=body).status_code == 200
        for _ in range(6):
            clock.now += timedelta(hours=1)
            relay.drain()
        assert web.get("/healthz").json()["given_up"] == 1
        assert web.get("/healthz").status_code == 503
        assert web.post("/admin/retry").status_code == 403
        world.chatwoot.fail_messages = False
        assert web.post("/admin/retry", headers=AUTH).json() == {"retried": 1}
        relay.drain()
        assert world.chatwoot.messages[0]["content"] == "Chào"
        assert web.get("/healthz").status_code == 200


class TestTheOfficialAccountWebhookAndApproval:
    def approve(self, web: TestClient, world: FakeWorld) -> None:
        added = web.post(
            "/admin/clients/oa",
            headers=AUTH,
            json={"name": "river", "account_id": ACCOUNT, "chatwoot_token": CHATWOOT_TOKEN},
        )
        assert added.json()["status"] == "needs_oa"
        query = parse_qs(urlsplit(added.json()["approval_url"]).query)
        world.openapi.challenges["river"] = query["code_challenge"][0]
        landed = web.get(
            "/zalo/oa/callback",
            params={
                "code": "good-code",
                "state": query["state"][0],
            },
        )
        assert landed.status_code == 200

    def test_an_approved_account_receives_signed_events_and_a_bad_signature_gets_403(
        self, web: TestClient, world: FakeWorld, relay: Relay
    ) -> None:
        self.approve(web, world)
        body = {
            "app_id": APP_ID,
            "event_name": "user_send_text",
            "timestamp": STAMP,
            "sender": {"id": "u-9"},
            "recipient": {"id": OA_ID},
            "message": {"msg_id": "o-1", "text": "Giá bao nhiêu?"},
        }
        raw = json.dumps(body).encode()
        signature = oa_signature(raw.decode(), STAMP)
        bad = web.post("/zalo/oa/webhook", content=raw, headers={"X-ZEvent-Signature": "0" * 64})
        assert bad.status_code == 403
        good = web.post("/zalo/oa/webhook", content=raw, headers={"X-ZEvent-Signature": signature})
        assert good.status_code == 200
        assert world.chatwoot.messages == []
        relay.drain()
        assert world.chatwoot.messages[0]["content"] == "Giá bao nhiêu?"

    def test_a_used_or_made_up_approval_link_gets_a_plain_400(self, web: TestClient) -> None:
        response = web.get("/zalo/oa/callback", params={"code": "c", "state": "s"})
        assert response.status_code == 400
        assert "expired" in response.text

    def test_a_new_approval_page_can_be_asked_for_by_name(
        self, web: TestClient, world: FakeWorld
    ) -> None:
        self.approve(web, world)
        again = web.post("/admin/clients/river/approval", headers=AUTH)
        assert again.json()["approval_url"].startswith("https://oauth.zaloapp.com/v4/oa/permission")
        assert web.post("/admin/clients/ghost/approval", headers=AUTH).status_code == 400


class TestChatwootsInboxWebhook:
    def test_a_reply_is_accepted_at_once_and_sent_to_zalo(
        self, web: TestClient, world: FakeWorld, relay: Relay
    ) -> None:
        add_bot(web)
        headers = {"X-Bot-Api-Secret-Token": world.bot.webhook["secret_token"]}
        web.post(
            "/zalo/bot/alpine",
            headers=headers,
            json={
                "event_name": "message.text.received",
                "message": {
                    "message_id": "m-1",
                    "date": 1,
                    "from": {"id": "u-1", "display_name": "Lan", "is_bot": False},
                    "chat": {"id": "u-1", "chat_type": "PRIVATE"},
                    "text": "Chào",
                },
            },
        )
        relay.drain()
        token = hook_of(world)
        payload = reply_payload(world, "Chào bạn")
        assert web.post(f"/zalo/chatwoot/alpine/{token}", json=payload).status_code == 200
        assert world.bot.sent == [("u-1", "Chào bạn")]

    def test_a_wrong_path_token_is_refused_and_sends_nothing(
        self, web: TestClient, world: FakeWorld
    ) -> None:
        add_bot(web)
        response = web.post("/zalo/chatwoot/alpine/wrong", json={"event": "message_created"})
        assert response.status_code == 403
        assert world.bot.sent == []


class TestSettings:
    ENV: ClassVar[dict[str, str]] = {
        "CHATWOOT_URL": "http://chatwoot.test/",
        "INBOX_CORE_ZALO_PUBLIC_ORIGIN": "https://relay.example.com/",
        "INBOX_CORE_ZALO_DATABASE_URL": "sqlite://",
        "INBOX_CORE_ZALO_ENCRYPTION_KEYS": generate_key_entry("k1"),
        "INBOX_CORE_ZALO_ADMIN_TOKEN": ADMIN,
    }

    def test_the_environment_describes_a_bot_only_relay(self) -> None:
        settings = ZaloSettings.from_env(self.ENV)
        assert (settings.chatwoot_url, settings.public_origin) == (
            "http://chatwoot.test",
            "https://relay.example.com",
        )
        assert settings.app_id == ""

    def test_the_three_app_settings_come_together(self) -> None:
        with pytest.raises(SettingsError, match="go together"):
            ZaloSettings.from_env({**self.ENV, "ZALO_APP_ID": APP_ID})
        settings = ZaloSettings.from_env(
            {
                **self.ENV,
                "ZALO_APP_ID": APP_ID,
                "ZALO_APP_SECRET": APP_SECRET,
                "ZALO_OA_SECRET": OA_SECRET,
            }
        )
        assert APP_SECRET not in repr(settings)
        assert ADMIN not in repr(settings)

    @pytest.mark.parametrize(
        ("change", "message"),
        [
            ({"INBOX_CORE_ZALO_PUBLIC_ORIGIN": "http://relay.example.com"}, "https"),
            ({"INBOX_CORE_ZALO_ADMIN_TOKEN": "short"}, "32 characters"),
            ({"CHATWOOT_URL": ""}, "CHATWOOT_URL is not set"),
            ({"INBOX_CORE_ZALO_CHATWOOT_HOOK_ORIGIN": "zalo-relay:8091"}, "http or https origin"),
            (
                {"INBOX_CORE_ZALO_CHATWOOT_HOOK_ORIGIN": "http://zalo-relay:8091/hooks"},
                "http or https origin",
            ),
        ],
    )
    def test_a_weak_or_missing_setting_names_the_variable_not_the_value(
        self, change: dict[str, str], message: str
    ) -> None:
        with pytest.raises(SettingsError, match=message):
            ZaloSettings.from_env({**self.ENV, **change})

    def test_chatwoot_gets_the_internal_hook_origin_while_zalo_keeps_the_public_one(
        self, tmp_path: Any
    ) -> None:
        # The multi-client host (docs/hosted.md) keeps every webhook Chatwoot calls off the
        # internet: Chatwoot reaches the relay on the shared network, Zalo on its public name.
        world = FakeWorld()
        env = {
            **self.ENV,
            "INBOX_CORE_ZALO_DATABASE_URL": f"sqlite:///{tmp_path / 'r.db'}",
            "INBOX_CORE_ZALO_CHATWOOT_HOOK_ORIGIN": "http://zalo-relay:8091/",
        }
        relay = ZaloSettings.from_env(env).build(world.client())
        try:
            relay.add_bot_client(
                "alpine", account_id=ACCOUNT, chatwoot_token=CHATWOOT_TOKEN, bot_token=BOT_TOKEN
            )
        finally:
            relay.store._engine.dispose()
        inbox = next(iter(world.chatwoot.inboxes.values()))
        assert inbox["channel"]["webhook_url"].startswith(
            "http://zalo-relay:8091/zalo/chatwoot/alpine/"
        )
        assert world.bot.webhook["url"] == "https://relay.example.com/zalo/bot/alpine"

    def test_the_settings_build_a_working_relay_with_its_tables(self, tmp_path: Any) -> None:
        env = {**self.ENV, "INBOX_CORE_ZALO_DATABASE_URL": f"sqlite:///{tmp_path / 'r.db'}"}
        relay = ZaloSettings.from_env(env).build(FakeWorld().client())
        try:
            assert relay.store.list_clients() == []
        finally:
            relay.store._engine.dispose()
