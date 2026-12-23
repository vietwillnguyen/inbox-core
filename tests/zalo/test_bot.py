"""The Zalo Bot Platform adapter, against the webhook samples in Zalo's own documentation."""

from __future__ import annotations

import httpx
import pytest

from inbox_core.zalo.bot import BotClient, parse_event, secret_matches
from inbox_core.zalo.model import ZaloError, ZaloQuotaError
from inbox_core.zalo.text import reply_parts
from tests.zalo.fakes import BOT_TOKEN, FakeBotPlatform

# Webhook bodies as bot.zaloplatforms.com/docs/webhook shows them.
TEXT = {
    "event_name": "message.text.received",
    "message": {
        "message_id": "m-1",
        "date": 1750316131602,
        "message_type": "CHAT_TEXT",
        "from": {"id": "u-1", "display_name": "Lan", "is_bot": False},
        "chat": {"id": "u-1", "chat_type": "PRIVATE"},
        "text": "Xin chào",
    },
}


def with_message(name: str, **fields: object) -> dict[str, object]:
    message = {**TEXT["message"], **fields}  # type: ignore[dict-item]
    return {"event_name": name, "message": message}


class TestReadingAnEvent:
    def test_a_text_message_keeps_its_words_sender_and_time(self) -> None:
        event = parse_event(TEXT)
        assert event is not None
        assert (event.kind, event.text, event.user_id, event.message_id) == (
            "text",
            "Xin chào",
            "u-1",
            "m-1",
        )
        assert (event.display_name, event.sent_at_ms, event.echo) == ("Lan", 1750316131602, False)

    @pytest.mark.parametrize(
        ("name", "fields", "kind", "urls"),
        [
            ("message.image.received", {"photo_url": "https://f.zdn.vn/a.jpg"}, "image", 1),
            ("message.sticker.received", {"sticker_url": "https://f.zdn.vn/s.png"}, "sticker", 1),
            ("message.voice.received", {"voice_url": "https://f.zdn.vn/v.m4a"}, "voice", 1),
            ("message.file.received", {"file_url": "https://f.zdn.vn/f.pdf"}, "file", 1),
            ("message.unsupported.received", {}, "unsupported", 0),
        ],
    )
    def test_media_events_carry_their_kind_and_address(
        self, name: str, fields: dict[str, str], kind: str, urls: int
    ) -> None:
        event = parse_event(with_message(name, **fields))
        assert event is not None
        assert (event.kind, len(event.media_urls)) == (kind, urls)

    def test_a_link_message_reads_as_its_caption_and_address(self) -> None:
        event = parse_event(
            with_message(
                "message.link.received", link_url="https://example.com/a", caption="Xem này"
            )
        )
        assert event is not None
        assert (event.kind, event.text) == ("link", "Xem này https://example.com/a")

    @pytest.mark.parametrize(
        "body",
        [
            {"event_name": "bot.started", "message": {}},
            with_message("message.text.received", chat={"id": "g-1", "chat_type": "GROUP"}),
            with_message(
                "message.text.received",
                **{"from": {"id": "b", "display_name": "B", "is_bot": True}},
            ),
            {"event_name": "message.text.received", "message": "text"},
            {},
        ],
    )
    def test_anything_that_is_not_a_customers_private_message_is_not_relayed(
        self, body: dict[str, object]
    ) -> None:
        assert parse_event(body) is None


class TestTheSecret:
    def test_only_the_registered_secret_passes(self) -> None:
        assert secret_matches("s" * 20, "s" * 20)
        assert not secret_matches("s" * 19, "s" * 20)
        assert not secret_matches(None, "s" * 20)
        assert not secret_matches("", "")


class TestSending:
    def client(self, fake: FakeBotPlatform) -> BotClient:
        http = httpx.Client(transport=httpx.MockTransport(fake.handle))
        return BotClient(BOT_TOKEN, http)

    def test_send_text_posts_to_the_chat_and_returns_the_message_id(self) -> None:
        fake = FakeBotPlatform()
        assert self.client(fake).send_text("u-1", "Chào bạn") == "bm1"
        assert fake.sent == [("u-1", "Chào bạn")]

    @pytest.mark.parametrize("status", [200, 429])
    def test_a_used_up_quota_is_its_own_error_whichever_way_zalo_answers(self, status: int) -> None:
        fake = FakeBotPlatform(quota_left=0, quota_status=status)
        with pytest.raises(ZaloQuotaError):
            self.client(fake).send_text("u-1", "hi")

    def test_a_refusal_names_the_code_and_never_the_token_or_the_text(self) -> None:
        bad = BotClient(
            "bad-token", httpx.Client(transport=httpx.MockTransport(FakeBotPlatform().handle))
        )
        with pytest.raises(ZaloError) as raised:
            bad.send_text("u-1", "a private sentence")
        assert raised.value.code == 401
        assert "bad-token" not in str(raised.value)
        assert "private" not in str(raised.value)

    def test_an_unreachable_zalo_error_does_not_carry_the_token_in_its_url(self) -> None:
        def down(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connect failed", request=request)

        client = BotClient(BOT_TOKEN, httpx.Client(transport=httpx.MockTransport(down)))
        with pytest.raises(ZaloError) as raised:
            client.get_me()
        assert BOT_TOKEN not in str(raised.value) + repr(raised.value.__cause__)


class TestTheTwoThousandCharacterLimit:
    def test_a_long_reply_becomes_parts_that_each_fit_and_lose_nothing(self) -> None:
        sentence = "Đây là một câu trả lời khá dài về giờ mở cửa. "
        text = sentence * 200
        parts = reply_parts(text)
        assert len(parts) > 1
        assert all(0 < len(part) <= 2000 for part in parts)
        assert " ".join(parts).split() == text.split()

    def test_a_reply_of_exactly_2000_characters_is_one_message(self) -> None:
        assert reply_parts("a" * 2000) == ["a" * 2000]
        assert [len(p) for p in reply_parts("a" * 2001)] == [2000, 1]
