"""The assistant's fixed replies: recognising "are you a bot?", and the texts it sends."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from inbox_core.config import ClientConfig, ConfigError, DeliveryPolicy
from inbox_core.fixed_replies import (
    IDENTITY_TEXTS,
    MAX_QUESTION,
    STILL_WAITING_TEXTS,
    identity_question,
)
from inbox_core.handoff import handoff_note
from tests.helpers import bike_config

ENGLISH = [
    "are you an AI",
    "Are you a bot?",
    "ARE YOU A BOT??",
    "are u a bot",
    "r u a bot",
    "Is this a real person?",
    "is this automated?",
    "Is this an automated message?",
    "Am I talking to a human?",
    "am i chatting with a bot",
    "Hi! Are you a bot or a real person? 🙂",
    "hey are you human",
    "Are you real?",
    "who are you?",
    "Who am I talking to?",
    "is anyone there?",
    "you're a bot",
    "Are these replies automated?",
    "are you an AI or not",
    "just curious, are you a bot?",
    "are you a machine?",
    "is this an AI chatbot",
]
VIETNAMESE = [
    "bạn là AI à",
    "Bạn là bot à?",
    "bạn có phải là AI không",
    "bạn có phải người thật không?",
    "đây là bot à",
    "bạn là người thật hả",
    "ad ơi bạn là người hay máy vậy",
    "có phải bot trả lời không",
    "mình đang nói chuyện với bot à",
    "tin nhắn tự động à",
    "bạn là ai",
    "em là robot hả",
    "alo shop là bot hả",
    "Ban la AI a",
]
NOT_THE_QUESTION = [
    "",
    "   ",
    "🙂",
    "are you open today?",
    "are you there",
    "Are you a bot? I need to cancel my booking",
    "can I talk to a human",
    "I want to speak to a real person",
    "Are you a member of the council?",
    "is this the library?",
    "who is the manager",
    "Is it a machine wash item?",
    "is it automatic?",
    "is that real?",
    "is it a machine?",
    "is this the real price?",
    "How can I volunteer?",
    "What are your opening hours?",
    "alo bạn có thể gúip tôi k",
    "bạn ơi",
    "ai có thể giúp tôi",
    "bạn có phải người Việt không",
    "bạn mấy tuổi",
    "ban co the giup toi khong",
    "is it automated?",
    "is that automated",
    "Có phải tự động không?",
    "phải tự động không",
    "là tự động à",
    "có phải máy không",
    "Đây là máy à?",
]


@pytest.mark.parametrize("text", ENGLISH)
def test_the_english_question_is_recognised(text: str) -> None:
    assert identity_question(text) == "en"


@pytest.mark.parametrize("text", VIETNAMESE)
def test_the_vietnamese_question_is_recognised(text: str) -> None:
    assert identity_question(text) == "vi"


@pytest.mark.parametrize("text", NOT_THE_QUESTION)
def test_anything_else_is_not(text: str) -> None:
    assert identity_question(text) is None


def test_a_long_message_is_never_only_the_question() -> None:
    padded = "are you a bot " + "haha " * (MAX_QUESTION // 5)
    assert identity_question(padded) is None
    assert identity_question("are you a bot haha") == "en"


def delivery(**values: Any) -> ClientConfig:
    base = bike_config()
    return dataclasses.replace(base, delivery=DeliveryPolicy(**values))


class TestTexts:
    def test_the_built_in_identity_answer_names_the_organisation(self) -> None:
        client = delivery()
        assert client.identity_text("en") == IDENTITY_TEXTS["en"].format(
            organisation="Example Bike Workshop"
        )
        assert "Example Bike Workshop" in client.identity_text("vi")
        assert "trợ lý tự động" in client.identity_text("vi")
        assert client.identity_text("xx") == client.identity_text("en")

    def test_the_client_replaces_the_identity_answer_by_language(self) -> None:
        client = delivery(identity={"vi": "Mình là trợ lý ảo."})
        assert client.identity_text("vi") == "Mình là trợ lý ảo."
        assert "automated assistant" in client.identity_text("en")

    def test_the_still_waiting_note_falls_back_to_the_holding_message(self) -> None:
        client = delivery(holding={"es": "Una persona le responderá."})
        assert client.still_waiting_text("en") == STILL_WAITING_TEXTS["en"].format(
            organisation="Example Bike Workshop"
        )
        # No built-in Spanish: the client's own words for that language.
        assert client.still_waiting_text("es") == "Una persona le responderá."
        assert delivery().still_waiting_text("es") is None

    def test_the_client_replaces_the_still_waiting_note(self) -> None:
        client = delivery(still_waiting={"en": "Still here."})
        assert client.still_waiting_text("en") == "Still here."

    @pytest.mark.parametrize("hours", [0, 0.5, 12, 720])
    def test_the_quiet_period_accepts_zero_to_thirty_days(self, hours: float) -> None:
        assert delivery(reengage_after_hours=hours).delivery.reengage_after_hours == hours

    @pytest.mark.parametrize("hours", [-1, 721, True, "12", float("nan"), float("inf")])
    def test_the_quiet_period_refuses_anything_else(self, hours: object) -> None:
        with pytest.raises(ConfigError, match="reengage_after_hours must be a number"):
            delivery(reengage_after_hours=hours)

    def test_the_default_quiet_period_is_twelve_hours(self) -> None:
        assert DeliveryPolicy().reengage_after_hours == 12

    def test_texts_are_checked(self) -> None:
        with pytest.raises(ConfigError) as caught:
            delivery(
                identity={"en": " ", "es": "Soy un asistente."},
                still_waiting={"en": "", "de": "Wir melden uns."},
            )
        problems = caught.value.problems
        assert "delivery.identity has an empty text for 'en'" in problems
        assert "delivery.still_waiting has an empty text for 'en'" in problems
        assert any("delivery.identity has text for 'es'" in p for p in problems)

    def test_a_still_waiting_language_must_be_configured(self) -> None:
        with pytest.raises(ConfigError, match="still_waiting has text for unconfigured language"):
            delivery(still_waiting={"de": "Wir melden uns."})

    def test_from_toml_tables(self) -> None:
        data = {
            "organisation": {"name": "Example Shop", "summary": "a made-up shop"},
            "triage": {
                "confidence_threshold": 0.6,
                "fallback_category": "other",
                "languages": {"en": "English", "vi": "Vietnamese"},
                "categories": [{"name": "other", "description": "anything"}],
            },
            "delivery": {
                "reengage_after_hours": 6,
                "still_waiting": {"vi": "Chúng tôi vẫn ở đây."},
                "identity": {"en": "I am the shop's automated assistant."},
            },
        }
        client = ClientConfig.from_mapping(data)
        assert client.delivery.reengage_after_hours == 6
        assert client.still_waiting_text("vi") == "Chúng tôi vẫn ở đây."
        assert client.identity_text("en") == "I am the shop's automated assistant."

    @pytest.mark.parametrize("name", ["still_waiting", "identity"])
    def test_a_text_table_must_be_a_table(self, name: str) -> None:
        data = {
            "organisation": {"name": "Example Shop", "summary": "a made-up shop"},
            "triage": {
                "confidence_threshold": 0.6,
                "fallback_category": "other",
                "languages": {"en": "English"},
                "categories": [{"name": "other", "description": "anything"}],
            },
            "delivery": {name: "text"},
        }
        with pytest.raises(ConfigError, match=f"delivery.{name} must be a table"):
            ClientConfig.from_mapping(data)


def test_the_staff_note_says_the_assistant_stepped_back_in() -> None:
    note = handoff_note(
        "hand_off", category="other", tier="needs_admin", reason="r", sources=(), reengaged_after=12
    )
    assert note.endswith(
        "inbox-core stepped back in: nobody had replied 12 hours after the hand-off "
        "when the visitor wrote again."
    )
    plain = handoff_note("answered", category="faq", tier="auto_answer", reason="", sources=())
    assert "stepped back in" not in plain
