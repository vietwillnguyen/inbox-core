"""The relay end to end over fake Zalo and a fake Chatwoot API inbox.

Intent sources: the task's brief (both official APIs, a client joins at run
time, replies at 2,000 characters, a used-up quota hands off to a person,
oa_send echoes count as a person's reply, a 168-hour reply window, single-use
refresh tokens stored before use, no text or token in a log).
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from inbox_core.chatwoot.meta import RELAY_ATTRIBUTE
from inbox_core.chatwoot.webhook import classify_event
from inbox_core.zalo.chatwoot import RELAY_MARK
from inbox_core.zalo.relay import Relay, RelayError
from inbox_core.zalo.store import ZaloStore
from tests.zalo.conftest import ORIGIN, Clock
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

# 2026-12-20 09:00:00 UTC in milliseconds, the fake clock's start.
STAMP = str(int(datetime(2026, 12, 20, 9, 0, tzinfo=UTC).timestamp() * 1000))


def bot_message(
    user: str = "u-1", text: str = "Xin chào", mid: str = "m-1", **extra: Any
) -> dict[str, Any]:
    message = {
        "message_id": mid,
        "date": 1750316131602,
        "from": {"id": user, "display_name": "Lan Anh", "is_bot": False},
        "chat": {"id": user, "chat_type": "PRIVATE"},
        "text": text,
        **extra,
    }
    return {"event_name": "message.text.received", "message": message}


def join_bot(relay: Relay, name: str = "alpine") -> None:
    relay.add_bot_client(
        name, account_id=ACCOUNT, chatwoot_token=CHATWOOT_TOKEN, bot_token=BOT_TOKEN, agent_bot_id=3
    )


def secret_of(world: FakeWorld) -> str:
    return world.bot.webhook["secret_token"]


def hook_of(world: FakeWorld) -> str:
    url: str = next(iter(world.chatwoot.inboxes.values()))["channel"]["webhook_url"]
    return url.rsplit("/", 1)[1]


def receive(relay: Relay, world: FakeWorld, **kw: Any) -> None:
    assert relay.accept_bot("alpine", secret_of(world), bot_message(**kw))
    relay.drain()


class TestAClientJoinsAtRunTime:
    def test_a_bot_token_makes_an_api_inbox_and_points_the_webhook_at_the_relay(
        self, relay: Relay, world: FakeWorld, store: ZaloStore
    ) -> None:
        join_bot(relay)
        inbox_id, inbox = next(iter(world.chatwoot.inboxes.items()))
        assert inbox["channel"]["type"] == "api"
        assert inbox["channel"]["webhook_url"].startswith(f"{ORIGIN}/zalo/chatwoot/alpine/")
        assert world.chatwoot.bots == {inbox_id: 3}
        assert world.bot.webhook["url"] == f"{ORIGIN}/zalo/bot/alpine"
        assert len(secret_of(world)) >= 8
        client = store.get_client("alpine")
        assert client is not None
        assert (client.status, client.inbox_id, client.route) == ("active", inbox_id, "bot")

    def test_a_token_zalo_refuses_adds_nothing(
        self, relay: Relay, world: FakeWorld, store: ZaloStore
    ) -> None:
        with pytest.raises(RelayError, match="bot token"):
            relay.add_bot_client(
                "alpine", account_id=ACCOUNT, chatwoot_token=CHATWOOT_TOKEN, bot_token="wrong"
            )
        assert store.get_client("alpine") is None
        assert world.chatwoot.inboxes == {}

    def test_a_refused_webhook_leaves_the_client_waiting_not_active(
        self, relay: Relay, world: FakeWorld, store: ZaloStore
    ) -> None:
        world.bot.refuse_set_webhook = True
        with pytest.raises(RelayError, match="webhook"):
            join_bot(relay)
        client = store.get_client("alpine")
        assert client is not None
        assert client.status == "needs_webhook"

    def test_a_name_must_be_new_and_plain(self, relay: Relay) -> None:
        join_bot(relay)
        with pytest.raises(RelayError, match="already exists"):
            join_bot(relay)
        with pytest.raises(RelayError, match="lower-case"):
            join_bot(relay, "Bad Name/..")


class TestACustomerWritesOnTheBotRoute:
    def test_the_message_arrives_in_the_clients_inbox_as_the_customers(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        join_bot(relay)
        receive(relay, world)
        (contact,) = world.chatwoot.contacts.values()
        assert contact["name"] == "Lan Anh"
        assert contact["identifier"] == "zalo:alpine:u-1"
        (message,) = world.chatwoot.messages
        assert (message["content"], message["message_type"]) == ("Xin chào", "incoming")
        assert message["content_attributes"] == {RELAY_MARK: True}

    def test_the_conversation_is_marked_as_the_relays_so_only_it_reads_as_zalo(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        join_bot(relay)
        receive(relay, world)
        (conversation,) = world.chatwoot.conversations.values()
        assert conversation["additional_attributes"] == {RELAY_ATTRIBUTE: "zalo"}

    def test_a_second_message_joins_the_same_conversation(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        join_bot(relay)
        receive(relay, world, mid="m-1")
        receive(relay, world, mid="m-2", text="Còn không?")
        assert len(world.chatwoot.conversations) == 1
        assert [m["content"] for m in world.chatwoot.messages] == ["Xin chào", "Còn không?"]

    def test_two_customers_get_two_conversations(self, relay: Relay, world: FakeWorld) -> None:
        join_bot(relay)
        receive(relay, world, user="u-1", mid="m-1")
        receive(relay, world, user="u-2", mid="m-2")
        assert len(world.chatwoot.conversations) == 2

    def test_zalo_sending_the_same_event_twice_posts_once(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        join_bot(relay)
        receive(relay, world)
        receive(relay, world)
        assert len(world.chatwoot.messages) == 1

    def test_a_wrong_secret_queues_nothing(self, relay: Relay, world: FakeWorld) -> None:
        join_bot(relay)
        assert not relay.accept_bot("alpine", "wrong-secret", bot_message())
        assert not relay.accept_bot("alpine", None, bot_message())
        assert not relay.accept_bot("nobody", secret_of(world), bot_message())
        assert relay.drain() == 0

    def test_a_paused_client_takes_nothing_until_resumed(
        self, relay: Relay, world: FakeWorld, store: ZaloStore
    ) -> None:
        join_bot(relay)
        store.set_status("alpine", "paused")
        assert not relay.accept_bot("alpine", secret_of(world), bot_message())
        store.set_status("alpine", "active")
        assert relay.accept_bot("alpine", secret_of(world), bot_message())

    def test_a_group_chat_is_not_relayed(self, relay: Relay, world: FakeWorld) -> None:
        join_bot(relay)
        body = bot_message()
        body["message"]["chat"]["chat_type"] = "GROUP"
        assert relay.accept_bot("alpine", secret_of(world), body)
        assert relay.drain() == 0


class TestFilesAndStickers:
    def photo(self, **kw: Any) -> dict[str, Any]:
        body = bot_message(photo_url="https://f1.zdn.vn/a/photo.jpg", caption="Ảnh sản phẩm", **kw)
        body["event_name"] = "message.image.received"
        del body["message"]["text"]
        return body

    def test_a_photo_from_zalos_host_is_attached_and_marked_for_a_person(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        join_bot(relay)
        world.files["https://f1.zdn.vn/a/photo.jpg"] = (b"\xff\xd8jpeg", "image/jpeg")
        assert relay.accept_bot("alpine", secret_of(world), self.photo())
        relay.drain()
        (message,) = world.chatwoot.messages
        assert message["files"] == ["photo.jpg"]
        assert message["content"] == "[Image] Ảnh sản phẩm"
        assert message["content_attributes"]["zalo_media"] == "image"

    def test_an_address_outside_zalos_hosts_is_never_fetched(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        join_bot(relay)
        body = self.photo()
        body["message"]["photo_url"] = "https://internal.example.com/secret.jpg"
        assert relay.accept_bot("alpine", secret_of(world), body)
        relay.drain()
        assert world.fetched == []
        (message,) = world.chatwoot.messages
        assert message["files"] == [] if "files" in message else True
        assert message["content_attributes"]["zalo_media"] == "image"

    def test_a_plain_http_or_lookalike_host_is_never_fetched(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        join_bot(relay)
        for index, url in enumerate(
            ("http://f1.zdn.vn/a.jpg", "https://zdn.vn.evil.example/a.jpg")
        ):
            body = self.photo(mid=f"x{index}")
            body["message"]["photo_url"] = url
            assert relay.accept_bot("alpine", secret_of(world), body)
        relay.drain()
        assert world.fetched == []

    def test_a_sticker_and_an_unsupported_message_reach_a_person_too(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        join_bot(relay)
        sticker = bot_message(mid="s-1", sticker_url="https://f1.zdn.vn/s.png")
        sticker["event_name"] = "message.sticker.received"
        unsupported = bot_message(mid="s-2")
        unsupported["event_name"] = "message.unsupported.received"
        for body in (sticker, unsupported):
            assert relay.accept_bot("alpine", secret_of(world), body)
        relay.drain()
        kinds = [m["content_attributes"]["zalo_media"] for m in world.chatwoot.messages]
        assert kinds == ["sticker", "unsupported"]

    def test_the_service_reads_a_marked_message_as_an_attachment_with_no_text(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        join_bot(relay)
        assert relay.accept_bot("alpine", secret_of(world), self.photo())
        relay.drain()
        inbox_id = next(iter(world.chatwoot.inboxes))
        payload = world.chatwoot.webhook(inbox_id, world.chatwoot.messages[0])
        payload["message_type"] = "incoming"
        assert classify_event(payload).attachments == 1


def reply_payload(world: FakeWorld, text: str, **written: Any) -> dict[str, Any]:
    """Chatwoot's webhook for a reply written in its own app (``written``: see ``add_reply``)."""
    inbox_id = next(iter(world.chatwoot.inboxes))
    conversation_id = next(iter(world.chatwoot.conversations))
    message = world.chatwoot.add_reply(conversation_id, text, **written)
    return world.chatwoot.webhook(inbox_id, message)


class TestAReplyGoesBackToZalo:
    def started(self, relay: Relay, world: FakeWorld) -> str:
        join_bot(relay)
        receive(relay, world)
        return hook_of(world)

    def test_a_staff_reply_is_sent_to_the_customer(self, relay: Relay, world: FakeWorld) -> None:
        hook = self.started(relay, world)
        assert relay.send_reply("alpine", hook, reply_payload(world, "Chào Lan Anh")) == "sent"
        assert world.bot.sent == [("u-1", "Chào Lan Anh")]

    def test_the_assistants_own_reply_is_sent_too(self, relay: Relay, world: FakeWorld) -> None:
        hook = self.started(relay, world)
        assert (
            relay.send_reply("alpine", hook, reply_payload(world, "Xin chào!", sender="agent_bot"))
            == "sent"
        )

    def test_a_reply_over_2000_characters_goes_as_parts_that_each_fit(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        hook = self.started(relay, world)
        text = ("Giờ mở cửa là tám giờ sáng đến năm giờ chiều. " * 90).strip()
        assert len(text) > 4000
        assert relay.send_reply("alpine", hook, reply_payload(world, text)) == "sent"
        parts = [sent for _, sent in world.bot.sent]
        assert len(parts) == 3
        assert all(len(p) <= 2000 for p in parts)
        assert " ".join(parts).split() == text.split()

    @pytest.mark.parametrize(
        "written",
        [
            {"private": True},
            {"incoming": True, "sender": "contact"},
            {"attributes": {RELAY_MARK: True}},
            {"sender": "contact"},
            {"files": []},  # empty text below
        ],
    )
    def test_only_a_public_reply_from_a_person_or_the_bot_is_sent(
        self, relay: Relay, world: FakeWorld, written: dict[str, Any]
    ) -> None:
        hook = self.started(relay, world)
        text = "" if written == {"files": []} else "text"
        assert relay.send_reply("alpine", hook, reply_payload(world, text, **written)) == "ignored"
        assert world.bot.sent == []

    @pytest.mark.parametrize(
        "changes",
        [
            {"event": "message_updated"},
            {"inbox": {"id": 999}, "conversation": {"id": 40, "inbox_id": 999}},
            {"conversation": {"id": 4040, "inbox_id": 10}},
        ],
    )
    def test_an_event_for_another_inbox_or_conversation_is_ignored(
        self, relay: Relay, world: FakeWorld, changes: dict[str, Any]
    ) -> None:
        hook = self.started(relay, world)
        payload = {**reply_payload(world, "text"), **changes}
        assert relay.send_reply("alpine", hook, payload) == "ignored"
        assert world.bot.sent == []

    def test_what_is_sent_is_chatwoots_stored_text_not_the_webhook_bodys(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        hook = self.started(relay, world)
        payload = {**reply_payload(world, "Nội dung thật"), "content": "Nội dung giả"}
        assert relay.send_reply("alpine", hook, payload) == "sent"
        assert world.bot.sent == [("u-1", "Nội dung thật")]

    def test_a_body_claiming_a_reply_that_chatwoot_does_not_have_sends_nothing(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        hook = self.started(relay, world)
        payload = {**reply_payload(world, "thật"), "id": 777777, "message_type": "outgoing"}
        assert relay.send_reply("alpine", hook, payload) == "refused"
        assert "no such message" in world.chatwoot.messages[-1]["content"]
        incoming = world.chatwoot.messages[0]  # the customer's own message
        forged = {**reply_payload(world, "x"), "id": incoming["id"]}
        assert relay.send_reply("alpine", hook, forged) == "ignored"
        assert world.bot.sent == []

    def test_chatwoot_sending_the_same_event_twice_sends_once(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        hook = self.started(relay, world)
        payload = reply_payload(world, "Một lần thôi")
        assert relay.send_reply("alpine", hook, payload) == "sent"
        assert relay.send_reply("alpine", hook, payload) == "ignored"
        assert len(world.bot.sent) == 1

    def test_a_reply_that_cannot_be_read_back_says_so_in_a_private_note(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        hook = self.started(relay, world)
        payload = reply_payload(world, "Xin chờ một chút")
        world.chatwoot.fail_listing = True
        assert relay.send_reply("alpine", hook, payload) == "refused"
        world.chatwoot.fail_listing = False
        note = world.chatwoot.messages[-1]
        assert note["private"] is True
        assert "could not be read back" in note["content"]
        assert world.bot.sent == []

    def test_a_reply_older_than_the_latest_twenty_messages_is_still_sent(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        hook = self.started(relay, world)
        payload = reply_payload(world, "Trả lời cũ")
        conversation_id = next(iter(world.chatwoot.conversations))
        for number in range(25):
            world.chatwoot.add_reply(
                conversation_id, f"sau {number}", incoming=True, sender="contact"
            )
        assert relay.send_reply("alpine", hook, payload) == "sent"
        assert world.bot.sent == [("u-1", "Trả lời cũ")]

    def test_a_wrong_hook_token_sends_nothing(self, relay: Relay, world: FakeWorld) -> None:
        self.started(relay, world)
        assert relay.send_reply("alpine", "guess", reply_payload(world, "x")) == "forbidden"
        assert world.bot.sent == []

    def test_a_reply_with_only_a_file_says_so_in_a_private_note(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        hook = self.started(relay, world)
        payload = reply_payload(world, "", files=["a.pdf"])
        assert relay.send_reply("alpine", hook, payload) == "refused"
        note = world.chatwoot.messages[-1]
        assert note["private"] is True
        assert "not sent to Zalo" in note["content"]
        assert world.bot.sent == []

    def test_a_refusal_from_zalo_leaves_a_private_note_with_the_code_only(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        hook = self.started(relay, world)
        world.bot.token = "rotated"
        assert relay.send_reply("alpine", hook, reply_payload(world, "Không gửi được")) == "refused"
        note = world.chatwoot.messages[-1]
        assert note["private"] is True
        assert "code 401" in note["content"]
        assert "Không gửi được" not in note["content"]


class TestAUsedUpQuotaHandsTheConversationToAPerson:
    @pytest.mark.parametrize("status", [200, 429])
    def test_the_conversation_is_labelled_opened_and_explained(
        self, relay: Relay, world: FakeWorld, status: int
    ) -> None:
        join_bot(relay)
        receive(relay, world)
        world.bot.quota_left, world.bot.quota_status = 0, status
        result = relay.send_reply("alpine", hook_of(world), reply_payload(world, "Trả lời"))
        assert result == "handed_off"
        conversation = next(iter(world.chatwoot.conversations.values()))
        assert conversation["labels"] == ["handoff"]
        assert conversation["status"] == "open"
        note = world.chatwoot.messages[-1]
        assert note["private"] is True
        assert "monthly message quota" in note["content"]

    def test_a_network_failure_is_a_refused_send_not_a_used_up_quota(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        join_bot(relay)
        receive(relay, world)
        world.bot.network_down = True
        result = relay.send_reply("alpine", hook_of(world), reply_payload(world, "Trả lời"))
        assert result == "refused"
        conversation = next(iter(world.chatwoot.conversations.values()))
        assert conversation["labels"] == []
        assert "monthly message quota" not in world.chatwoot.messages[-1]["content"]

    def test_a_send_that_works_again_after_the_quota_renews_is_sent(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        join_bot(relay)
        receive(relay, world)
        world.bot.quota_left = 0
        relay.send_reply("alpine", hook_of(world), reply_payload(world, "một"))
        world.bot.quota_left = None
        assert relay.send_reply("alpine", hook_of(world), reply_payload(world, "hai hai")) == "sent"


class TestInboxFailuresDoNotLoseTheMessage:
    def test_an_event_waits_and_is_retried_when_chatwoot_is_down(
        self, relay: Relay, world: FakeWorld, clock: Clock
    ) -> None:
        join_bot(relay)
        world.chatwoot.fail_messages = True
        assert relay.accept_bot("alpine", secret_of(world), bot_message())
        assert relay.drain() == 1  # one attempt, then it waits
        assert world.chatwoot.messages == []
        clock.now += timedelta(seconds=11)
        world.chatwoot.fail_messages = False
        relay.drain()
        assert [m["content"] for m in world.chatwoot.messages] == ["Xin chào"]
        assert relay.drain() == 0


class TestTheOfficialAccountRoute:
    def event(self, name: str = "user_send_text", **message: Any) -> tuple[bytes, str]:
        body = {
            "app_id": APP_ID,
            "event_name": name,
            "timestamp": STAMP,
            "sender": {"id": "u-9"},
            "recipient": {"id": OA_ID},
            "message": {"msg_id": "o-1", "text": "Cho tôi hỏi giá", **message},
        }
        raw = json.dumps(body).encode()
        return raw, oa_signature(raw.decode(), STAMP)

    def approve(self, relay: Relay, world: FakeWorld) -> None:
        url = relay.start_oa_client("river", account_id=ACCOUNT, chatwoot_token=CHATWOOT_TOKEN)
        from urllib.parse import parse_qs, urlsplit

        query = parse_qs(urlsplit(url).query)
        world.openapi.challenges["river"] = query["code_challenge"][0]
        relay.finish_oa("good-code", query["state"][0])

    def test_the_administrators_approval_activates_the_client_with_encrypted_tokens(
        self, relay: Relay, world: FakeWorld, store: ZaloStore
    ) -> None:
        url = relay.start_oa_client("river", account_id=ACCOUNT, chatwoot_token=CHATWOOT_TOKEN)
        assert url.startswith("https://oauth.zaloapp.com/v4/oa/permission?")
        pending = store.get_client("river")
        assert pending is not None
        assert pending.status == "needs_oa"
        inbox = next(iter(world.chatwoot.inboxes.values()))
        assert inbox["channel"]["additional_attributes"] == {"agent_reply_time_window": 168}
        self.approve_from(relay, world, url)
        client = store.get_client("river")
        assert client is not None
        assert (client.status, client.oa_id, client.oa_access, client.oa_refresh) == (
            "active",
            OA_ID,
            "access-1",
            "refresh-1",
        )

    def approve_from(self, relay: Relay, world: FakeWorld, url: str) -> None:
        from urllib.parse import parse_qs, urlsplit

        query = parse_qs(urlsplit(url).query)
        world.openapi.challenges["river"] = query["code_challenge"][0]
        relay.finish_oa("good-code", query["state"][0])

    def test_the_account_is_the_one_zalo_names_for_the_token_not_the_return_address(
        self, relay: Relay, world: FakeWorld, store: ZaloStore
    ) -> None:
        world.openapi.oa_id = "4440002"
        self.approve(relay, world)
        client = store.get_client("river")
        assert client is not None
        assert client.oa_id == "4440002"

    def test_an_account_that_already_belongs_to_another_client_is_refused(
        self, relay: Relay, world: FakeWorld, store: ZaloStore
    ) -> None:
        self.approve(relay, world)
        url = relay.start_oa_client("second", account_id=ACCOUNT, chatwoot_token=CHATWOOT_TOKEN)
        from urllib.parse import parse_qs, urlsplit

        query = parse_qs(urlsplit(url).query)
        world.openapi.challenges["second"] = query["code_challenge"][0]
        with pytest.raises(RelayError, match="another client"):
            relay.finish_oa("good-code", query["state"][0])
        second = store.get_client("second")
        assert second is not None
        assert second.status == "needs_oa"

    def test_an_approval_link_works_once_and_a_made_up_state_never(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        url = relay.start_oa_client("river", account_id=ACCOUNT, chatwoot_token=CHATWOOT_TOKEN)
        self.approve_from(relay, world, url)
        with pytest.raises(RelayError, match="not valid"):
            self.approve_from(relay, world, url)
        with pytest.raises(RelayError, match="not valid"):
            relay.finish_oa("good-code", "made-up")

    def test_a_signed_message_is_queued_then_relayed_for_the_account_it_names(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        self.approve(relay, world)
        raw, sig = self.event()
        assert relay.accept_oa(raw, sig, json.loads(raw))
        assert world.chatwoot.messages == []  # answered first, relayed from the queue
        relay.drain()
        (message,) = world.chatwoot.messages
        assert (message["content"], message["message_type"]) == ("Cho tôi hỏi giá", "incoming")

    def test_a_bad_signature_queues_nothing(self, relay: Relay, world: FakeWorld) -> None:
        self.approve(relay, world)
        raw, _ = self.event()
        assert not relay.accept_oa(raw, "0" * 64, json.loads(raw))
        assert not relay.accept_oa(raw, None, json.loads(raw))
        assert relay.drain() == 0

    def test_an_event_for_an_unknown_account_is_acknowledged_and_dropped(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        raw, sig = self.event()
        assert relay.accept_oa(raw, sig, json.loads(raw))
        assert relay.drain() == 0

    def echo(self, relay: Relay, mid: str, text: str = "Đã có hàng") -> None:
        body = {
            "app_id": APP_ID,
            "event_name": "oa_send_text",
            "timestamp": str(int(STAMP) + 100),
            "sender": {"id": OA_ID},
            "recipient": {"id": "u-9"},
            "message": {"msg_id": mid, "text": text},
        }
        raw = json.dumps(body).encode()
        assert relay.accept_oa(raw, oa_signature(raw.decode(), str(int(STAMP) + 100)), body)

    def test_a_reply_typed_in_the_zalo_app_arrives_as_a_persons_reply(
        self, relay: Relay, world: FakeWorld, clock: Clock
    ) -> None:
        self.approve(relay, world)
        raw, sig = self.event()
        relay.accept_oa(raw, sig, json.loads(raw))
        self.echo(relay, "typed-by-admin")
        clock.now += timedelta(seconds=6)
        relay.drain()
        echo = world.chatwoot.messages[-1]
        assert (echo["message_type"], echo["content"]) == ("outgoing", "Đã có hàng")
        assert echo["content_attributes"]["external_echo"] is True
        # What the service reads as a person's reply, with the sender Chatwoot gives it.
        payload = world.chatwoot.webhook(10, echo)
        assert payload["sender"]["type"] == "user"
        assert classify_event(payload).kind == "agent_reply"

    @pytest.mark.parametrize("echo_first", [False, True])
    def test_the_echo_of_a_reply_the_relay_sent_is_not_posted_again(
        self, relay: Relay, world: FakeWorld, clock: Clock, echo_first: bool
    ) -> None:
        self.approve(relay, world)
        raw, sig = self.event()
        relay.accept_oa(raw, sig, json.loads(raw))
        relay.drain()
        hook = hook_of(world)
        payload = reply_payload(world, "Giá là 100k")
        before = len(world.chatwoot.messages)
        if echo_first:
            # Zalo can deliver the echo before the send call has returned.
            self.echo(relay, "om1", "Giá là 100k")
            relay.drain()
        assert relay.send_reply("river", hook, payload) == "sent"
        if not echo_first:
            self.echo(relay, "om1", "Giá là 100k")  # Zalo's id for the message just sent
        clock.now += timedelta(seconds=6)
        relay.drain()
        assert len(world.chatwoot.messages) == before

    def test_a_reply_goes_out_through_the_account_in_parts_of_2000(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        self.approve(relay, world)
        raw, sig = self.event()
        relay.accept_oa(raw, sig, json.loads(raw))
        relay.drain()
        text = "Một câu khá dài để thử giới hạn. " * 100
        assert relay.send_reply("river", hook_of(world), reply_payload(world, text)) == "sent"
        assert all(len(t) <= 2000 for _, _, t in world.openapi.sent)
        assert len(world.openapi.sent) == 2
        assert {user for _, user, _ in world.openapi.sent} == {"u-9"}

    def test_zalo_refuses_after_seven_days_so_the_relay_does_not_try(
        self, relay: Relay, world: FakeWorld, clock: Clock
    ) -> None:
        self.approve(relay, world)
        raw, sig = self.event()
        relay.accept_oa(raw, sig, json.loads(raw))
        relay.drain()
        clock.now += timedelta(hours=167)
        assert relay.send_reply("river", hook_of(world), reply_payload(world, "kịp")) == "sent"
        clock.now += timedelta(hours=2)
        assert relay.send_reply("river", hook_of(world), reply_payload(world, "muộn")) == "refused"
        assert [t for _, _, t in world.openapi.sent] == ["kịp"]
        assert "7 days" in world.chatwoot.messages[-1]["content"]

    def test_the_new_token_pair_is_stored_before_the_access_token_is_used(
        self, relay: Relay, world: FakeWorld, store: ZaloStore, clock: Clock
    ) -> None:
        self.approve(relay, world)
        raw, sig = self.event()
        relay.accept_oa(raw, sig, json.loads(raw))
        relay.drain()
        clock.now += timedelta(hours=26)  # past the 90,000-second life of the first pair
        seen_at_send: list[str] = []

        def watch() -> None:
            client = store.get_client("river")
            assert client is not None
            seen_at_send.append(client.oa_access + "|" + client.oa_refresh)

        world.openapi.before_send = watch
        relay2 = Relay(
            store,
            chatwoot_url="http://chatwoot.test",
            public_origin=ORIGIN,
            http=world.client(),
            oa_app=relay._oa_app,
            clock=clock,
        )
        assert (
            relay2.send_reply("river", hook_of(world), reply_payload(world, "sau một ngày"))
            == "sent"
        )
        assert seen_at_send == ["access-2|refresh-2"]
        assert world.openapi.spent_refresh == {"refresh-1"}
        assert world.openapi.sent[-1][0] == "access-2"

    def test_a_token_zalo_calls_invalid_is_refreshed_once_and_the_send_retried(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        self.approve(relay, world)
        raw, sig = self.event()
        relay.accept_oa(raw, sig, json.loads(raw))
        relay.drain()
        world.openapi.valid_access = set()  # revoked early, though the clock says fresh
        assert relay.send_reply("river", hook_of(world), reply_payload(world, "thử lại")) == "sent"
        assert world.openapi.sent[-1][0] == "access-2"

    def test_a_refresh_token_zalo_will_not_take_stops_the_client_and_says_why(
        self, relay: Relay, world: FakeWorld, store: ZaloStore, clock: Clock
    ) -> None:
        self.approve(relay, world)
        raw, sig = self.event()
        relay.accept_oa(raw, sig, json.loads(raw))
        relay.drain()
        clock.now += timedelta(hours=26)
        world.openapi.refresh = "someone-else-used-it"
        assert relay.send_reply("river", hook_of(world), reply_payload(world, "x")) == "refused"
        client = store.get_client("river")
        assert client is not None
        assert client.status == "needs_oa"
        assert "code" in world.chatwoot.messages[-1]["content"]


class TestNoTextAndNoTokenInALog:
    def test_a_full_conversation_logs_identifiers_and_counts_only(
        self, relay: Relay, world: FakeWorld, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.DEBUG)
        join_bot(relay)
        world.chatwoot.fail_messages = True
        relay.accept_bot("alpine", secret_of(world), bot_message(text="MÃ-RIÊNG-TƯ-12345"))
        relay.drain()
        world.chatwoot.fail_messages = False
        relay.drain()
        hook = hook_of(world)
        relay.send_reply("alpine", hook, reply_payload(world, "TRẢ-LỜI-RIÊNG-TƯ"))
        world.bot.quota_left = 0
        relay.send_reply("alpine", hook, reply_payload(world, "TRẢ-LỜI-HAI"))
        logged = "\n".join(r.getMessage() + str(r.exc_text) for r in caplog.records)
        secrets_ = ("MÃ-RIÊNG-TƯ", "TRẢ-LỜI", BOT_TOKEN, CHATWOOT_TOKEN, secret_of(world), hook)
        for secret in secrets_:
            assert secret not in logged
        assert "zalo" in logged  # something was logged, so the check could fail

    def test_the_official_account_route_logs_no_text_token_secret_code_or_verifier(
        self,
        relay: Relay,
        world: FakeWorld,
        store: ZaloStore,
        clock: Clock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.DEBUG)
        route = TestTheOfficialAccountRoute()
        route.approve(relay, world)
        raw, sig = route.event(text="MÃ-RIÊNG-TƯ-OA")
        relay.accept_oa(raw, sig, json.loads(raw))
        relay.drain()
        hook = hook_of(world)
        relay.send_reply("river", hook, reply_payload(world, "TRẢ-LỜI-OA"))
        clock.now += timedelta(hours=25)
        relay.refresh_due()  # a refresh that Zalo accepts
        world.openapi.refresh = "someone-elses"  # and one it refuses
        clock.now += timedelta(hours=25)
        relay.refresh_due()
        client = store.get_client("river")
        assert client is not None
        assert client.status == "needs_oa"
        logged = "\n".join(r.getMessage() + str(r.exc_text) for r in caplog.records)
        values = (
            "MÃ-RIÊNG-TƯ-OA",
            "TRẢ-LỜI-OA",
            "access-0",
            "access-1",
            "access-2",
            "refresh-0",
            "refresh-1",
            "refresh-2",
            "someone-elses",
            "good-code",
            APP_SECRET,
            OA_SECRET,
            CHATWOOT_TOKEN,
            hook,
            *world.openapi.verifiers,
        )
        assert world.openapi.verifiers, "the approval sent a PKCE verifier to Zalo"
        for value in values:
            assert value not in logged
        assert "zalo" in logged


class TestARelayThatCannotReachChatwootRecovers:
    def test_a_deleted_conversation_is_made_again_and_the_message_still_arrives(
        self, relay: Relay, world: FakeWorld
    ) -> None:
        join_bot(relay)
        receive(relay, world, mid="m-1")
        (old,) = world.chatwoot.conversations
        world.chatwoot.delete_conversation(old)
        receive(relay, world, mid="m-2", text="Còn đó không?")
        (new,) = world.chatwoot.conversations
        assert new != old
        assert world.chatwoot.messages[-1]["conversation_id"] == new
        assert world.chatwoot.messages[-1]["content"] == "Còn đó không?"
        assert len(world.chatwoot.contacts) == 1  # the same customer, not a second contact

    def test_a_contact_chatwoot_already_has_is_reused_not_refused(
        self, relay: Relay, world: FakeWorld, store: ZaloStore
    ) -> None:
        join_bot(relay)
        receive(relay, world, mid="m-1")
        store.drop_thread("alpine", "u-1")  # a first try that died before saving its thread
        receive(relay, world, mid="m-2", text="Lần hai")
        assert len(world.chatwoot.contacts) == 1
        assert len(world.chatwoot.conversations) == 2
        assert world.chatwoot.messages[-1]["content"] == "Lần hai"


class TestAnOfficialAccountWhoseTokenStopsWorking:
    def approved(self, relay: Relay, world: FakeWorld) -> None:
        TestTheOfficialAccountRoute().approve(relay, world)

    def test_a_network_error_on_refresh_does_not_stop_the_client(
        self, relay: Relay, world: FakeWorld, store: ZaloStore, clock: Clock
    ) -> None:
        self.approved(relay, world)
        clock.now += timedelta(hours=26)
        world.openapi.network_down = True
        raw, sig = TestTheOfficialAccountRoute().event()
        relay.accept_oa(raw, sig, json.loads(raw))
        relay.drain()
        assert relay.send_reply("river", hook_of(world), reply_payload(world, "x")) == "refused"
        client = store.get_client("river")
        assert client is not None
        assert client.status == "active"

    def test_customers_keep_arriving_while_the_account_waits_for_an_approval(
        self, relay: Relay, world: FakeWorld, store: ZaloStore
    ) -> None:
        self.approved(relay, world)
        store.set_status("river", "needs_oa")
        raw, sig = TestTheOfficialAccountRoute().event()
        assert relay.accept_oa(raw, sig, json.loads(raw))
        relay.drain()
        assert world.chatwoot.messages[0]["content"] == "Cho tôi hỏi giá"

    def test_the_tokens_are_refreshed_before_they_run_out_and_only_then(
        self, relay: Relay, world: FakeWorld, store: ZaloStore, clock: Clock
    ) -> None:
        self.approved(relay, world)
        relay.refresh_due()
        assert world.openapi.issued == 1  # a day of life left: nothing to do
        clock.now += timedelta(hours=24, minutes=30)
        relay.refresh_due()
        client = store.get_client("river")
        assert client is not None
        assert (client.oa_access, client.oa_refresh) == ("access-2", "refresh-2")

    def test_a_failed_scheduled_refresh_is_logged_and_never_raised(
        self, relay: Relay, world: FakeWorld, clock: Clock
    ) -> None:
        self.approved(relay, world)
        clock.now += timedelta(hours=25)
        world.openapi.network_down = True
        relay.refresh_due()  # no exception


class TestResumingAClient:
    def test_a_bot_whose_webhook_was_refused_works_again_once_zalo_accepts_it(
        self, relay: Relay, world: FakeWorld, store: ZaloStore
    ) -> None:
        world.bot.refuse_set_webhook = True
        with pytest.raises(RelayError):
            join_bot(relay)
        with pytest.raises(RelayError, match="webhook"):
            relay.resume("alpine")
        world.bot.refuse_set_webhook = False
        relay.resume("alpine")
        client = store.get_client("alpine")
        assert client is not None
        assert client.status == "active"
        assert world.bot.webhook["secret_token"] == client.bot_secret

    def test_an_account_without_tokens_stays_waiting_for_its_approval(
        self, relay: Relay, store: ZaloStore
    ) -> None:
        relay.start_oa_client("river", account_id=ACCOUNT, chatwoot_token=CHATWOOT_TOKEN)
        store.set_status("river", "paused")
        relay.resume("river")
        client = store.get_client("river")
        assert client is not None
        assert client.status == "needs_oa"

    def test_an_unknown_client_cannot_be_resumed(self, relay: Relay) -> None:
        with pytest.raises(RelayError, match="no such client"):
            relay.resume("ghost")
