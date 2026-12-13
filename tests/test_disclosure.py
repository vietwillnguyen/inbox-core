"""Saying the assistant is automated at the start of a stretch of automatic replies."""

from __future__ import annotations

import dataclasses
import secrets
from typing import Any

import pytest

from inbox_core.config import (
    DEFAULT_DISCLOSURE_AFTER_HOURS,
    MAX_DISCLOSURE,
    ClientConfig,
    ConfigError,
    DeliveryPolicy,
)
from inbox_core.crypto import FieldCipher
from inbox_core.delivery import DeliveryMode
from inbox_core.messages import OutboundReply
from inbox_core.store.memory import InMemoryConversationStore
from inbox_core.testing.fakes import FakeClassifier, RecordingSink, signals
from tests.helpers import bike_config, message
from tests.test_pipeline import HOLDING, QUESTION, Harness, config, harness
from tests.test_reengage import REFUND, Clock

DISCLOSURE = "You are talking to the Example Bike Workshop bot."
DISCLOSURE_VI = "Bạn đang trò chuyện với bot của Example Bike Workshop."


def disclosing(
    clock: Clock,
    *,
    mode: str = "auto",
    sees: bool = True,
    sink: RecordingSink | None = None,
    client: ClientConfig | None = None,
    **delivery: Any,
) -> Harness:
    """A pipeline over a store on ``clock``, with the disclosure on."""
    store = InMemoryConversationStore(
        cipher=FieldCipher({"k1": secrets.token_bytes(32)}, "k1"), clock=clock
    )
    classifier = FakeClassifier(
        by_message={f"refund-{n}": signals("refund") for n in range(1, 5)},
        default=signals("faq"),
    )
    values: dict[str, Any] = {
        "max_bot_replies_per_conversation": 10,
        "disclosure": {"en": DISCLOSURE},
    }
    values.update(delivery)
    return harness(
        classifier=classifier,
        store=store,
        sink=sink,
        client=client or config(mode, **values),
        sees_person_replies=sees,
        clock=clock,
    )


def prefaced(text: str, disclosure: str = DISCLOSURE) -> bool:
    return text.startswith(f"{disclosure}\n\n") and len(text) > len(disclosure) + 2


class TestOffByDefault:
    def test_no_reply_is_changed_without_a_disclosure(self) -> None:
        assert DeliveryPolicy().disclosure == {}
        h = harness()
        record = h.pipeline.process(message(QUESTION))
        assert record.decision == "answered"
        assert "disclosed" not in record.tags
        assert not h.sink.sent[0].text.startswith("You are talking")
        assert config().disclosure_text("en") is None

    def test_a_hand_off_without_one_sends_the_holding_message_as_written(self) -> None:
        h = harness(classifier=FakeClassifier(default=signals("refund")))
        h.pipeline.process(message(REFUND))
        assert [r.text for r in h.sink.sent] == [HOLDING]


class TestFirstReply:
    def test_the_first_answer_starts_with_it_and_later_ones_do_not(self) -> None:
        clock = Clock()
        h = disclosing(clock)
        first = h.pipeline.process(message(QUESTION, message_id="m1"))
        assert first.decision == "answered"
        assert "disclosed" in first.tags
        assert prefaced(h.sink.sent[0].text)
        clock.later(0.5)
        second = h.pipeline.process(message(QUESTION, message_id="m2"))
        assert second.decision == "answered"
        assert "disclosed" not in second.tags
        assert not h.sink.sent[1].text.startswith(DISCLOSURE)
        # The rest of the first reply is the second reply's text.
        assert h.sink.sent[0].text == f"{DISCLOSURE}\n\n{h.sink.sent[1].text}"

    def test_a_holding_message_that_is_the_first_reply_starts_with_it_once(self) -> None:
        clock = Clock()
        h = disclosing(clock, sees=False)
        record = h.pipeline.process(message(REFUND, message_id="refund-1"))
        assert record.decision == "handed_off"
        assert "disclosed" in record.tags
        assert [r.text for r in h.sink.sent] == [f"{DISCLOSURE}\n\n{HOLDING}"]

    def test_a_holding_message_after_a_disclosed_answer_does_not_repeat_it(self) -> None:
        clock = Clock()
        h = disclosing(clock)
        h.pipeline.process(message(QUESTION, message_id="m1"))
        clock.later(0.2)
        record = h.pipeline.process(message(REFUND, message_id="refund-1"))
        assert record.decision == "handed_off"
        assert "disclosed" not in record.tags
        assert h.sink.sent[-1].text == HOLDING

    def test_the_identity_answer_is_its_own_disclosure(self) -> None:
        clock = Clock()
        h = disclosing(clock)
        record = h.pipeline.process(message("are you a bot?", message_id="m1"))
        assert record.decision == "answered"
        assert "disclosed" not in record.tags
        assert h.sink.sent[0].text.startswith("I'm an automated assistant")
        clock.later(0.2)
        h.pipeline.process(message(QUESTION, message_id="m2"))
        assert not h.sink.sent[1].text.startswith(DISCLOSURE)

    def test_each_conversation_gets_its_own(self) -> None:
        clock = Clock()
        h = disclosing(clock)
        h.pipeline.process(message(QUESTION, message_id="m1", thread="conv-1"))
        h.pipeline.process(message(QUESTION, message_id="m2", thread="conv-2"))
        assert all(prefaced(r.text) for r in h.sink.sent)

    def test_it_is_in_the_replys_language_else_the_default_languages(self) -> None:
        clock = Clock()
        client = dataclasses.replace(
            bike_config(languages={"en": "English", "vi": "Vietnamese", "es": "Spanish"}),
            delivery=DeliveryPolicy(
                mode=DeliveryMode.AUTO,
                auto_languages=frozenset({"en", "vi", "es"}),
                max_bot_replies_per_conversation=10,
                disclosure={"en": DISCLOSURE, "vi": DISCLOSURE_VI},
            ),
        )
        h = disclosing(clock, client=client)
        h.classifier.by_message = {
            "vi-1": signals("faq", language="vi"),
            "es-1": signals("faq", language="es"),
        }
        h.pipeline.process(message(QUESTION, message_id="vi-1", thread="conv-vi"))
        h.pipeline.process(message(QUESTION, message_id="es-1", thread="conv-es"))
        vi, es = h.sink.sent
        assert prefaced(vi.text, DISCLOSURE_VI)
        # Spanish has no text of its own: the default language's.
        assert prefaced(es.text, DISCLOSURE)

    def test_a_failed_answer_and_the_holding_message_carry_it_once_between_them(self) -> None:
        class RefusesAnswers(RecordingSink):
            def send_to_public(self, reply: OutboundReply) -> str | None:
                self.sent.append(reply)
                if reply.kind != "holding":
                    raise ConnectionError("down")
                return f"sent-{len(self.sent)}"

        clock = Clock()
        h = disclosing(clock, sink=RefusesAnswers())
        record = h.pipeline.process(message(QUESTION, message_id="m1"))
        assert record.decision == "handed_off"
        answer, holding = h.sink.sent
        # The failed send may have reached the visitor, so it is not said again.
        assert prefaced(answer.text)
        assert holding.text == HOLDING


class TestPersonStepsIn:
    def test_stepping_back_into_an_unanswered_hand_off_says_it_again_once(self) -> None:
        clock = Clock()
        h = disclosing(clock)
        h.pipeline.process(message(REFUND, message_id="refund-1"))
        assert prefaced(h.sink.sent[-1].text)
        clock.later(13)
        stepped = h.pipeline.process(message(QUESTION, message_id="m2"))
        assert (stepped.decision, "reengaged" in stepped.tags) == ("answered", True)
        assert "disclosed" in stepped.tags
        assert prefaced(h.sink.sent[-1].text)
        clock.later(0.2)
        again = h.pipeline.process(message(QUESTION, message_id="m3"))
        assert again.decision == "answered"
        assert not h.sink.sent[-1].text.startswith(DISCLOSURE)

    def test_a_still_waiting_note_after_stepping_in_starts_with_it(self) -> None:
        clock = Clock()
        h = disclosing(clock)
        h.pipeline.process(message(REFUND, message_id="refund-1"))
        clock.later(13)
        record = h.pipeline.process(message(REFUND, message_id="refund-2"))
        assert record.decision == "handed_off"
        assert h.sink.sent[-1].kind == "still_waiting"
        assert prefaced(h.sink.sent[-1].text)

    def test_the_first_reply_after_a_person_hands_the_conversation_back(self) -> None:
        clock = Clock()
        h = disclosing(clock)
        h.pipeline.process(message(QUESTION, message_id="m1"))
        clock.later(0.5)
        h.pipeline.person_replied("web", "conv-1", "sender", message_id="agent-1")
        clock.later(0.5)
        assert h.pipeline.process(message(QUESTION, message_id="m2")).decision == (
            "left_for_person"
        )
        h.pipeline.resume("web", "conv-1")
        clock.later(0.1)
        record = h.pipeline.process(message(QUESTION, message_id="m3"))
        assert (record.decision, "disclosed" in record.tags) == ("answered", True)
        assert prefaced(h.sink.sent[-1].text)
        clock.later(0.1)
        h.pipeline.process(message(QUESTION, message_id="m4"))
        assert not h.sink.sent[-1].text.startswith(DISCLOSURE)


class TestLongGap:
    def test_it_is_said_again_after_a_day_by_default(self) -> None:
        assert DEFAULT_DISCLOSURE_AFTER_HOURS == 24
        clock = Clock()
        h = disclosing(clock)
        h.pipeline.process(message(QUESTION, message_id="m1"))
        clock.later(23.9)
        h.pipeline.process(message(QUESTION, message_id="m2"))
        assert not h.sink.sent[-1].text.startswith(DISCLOSURE)
        clock.later(24)
        record = h.pipeline.process(message(QUESTION, message_id="m3"))
        assert "disclosed" in record.tags
        assert prefaced(h.sink.sent[-1].text)

    def test_the_gap_is_the_clients_to_set(self) -> None:
        clock = Clock()
        h = disclosing(clock, disclosure_after_hours=2)
        h.pipeline.process(message(QUESTION, message_id="m1"))
        clock.later(2)
        h.pipeline.process(message(QUESTION, message_id="m2"))
        assert prefaced(h.sink.sent[-1].text)

    def test_zero_hours_turns_only_the_gap_off(self) -> None:
        clock = Clock()
        h = disclosing(clock, disclosure_after_hours=0)
        h.pipeline.process(message(QUESTION, message_id="m1"))
        assert prefaced(h.sink.sent[-1].text)
        clock.later(24 * 20)
        h.pipeline.process(message(QUESTION, message_id="m2"))
        assert not h.sink.sent[-1].text.startswith(DISCLOSURE)


class TestDraftsAPersonSends:
    def test_a_held_draft_never_has_it_and_is_sent_as_approved(self) -> None:
        clock = Clock()
        h = disclosing(clock, mode="draft")
        record = h.pipeline.process(message(QUESTION, message_id="m1"))
        assert record.decision == "answer_held"
        assert "disclosed" not in record.tags
        (held,) = h.sink.held
        assert not held.text.startswith(DISCLOSURE)
        conversation = h.store.find_conversation("web", "conv-1")
        assert conversation is not None
        (draft,) = h.pipeline.drafts.pending(conversation.id)
        assert not draft.text.startswith(DISCLOSURE)
        h.pipeline.drafts.send(draft.id, reviewer="chatwoot-user:5")
        assert h.sink.sent[-1].text == held.text

    def test_the_next_automatic_reply_after_a_person_sent_a_draft_has_it(self) -> None:
        clock = Clock()
        h = disclosing(clock, mode="draft")
        # Fixed text is sent in draft mode: the identity answer is the first
        # automatic reply, and it discloses by itself.
        h.pipeline.process(message("are you a bot?", message_id="m0"))
        clock.later(0.1)
        h.pipeline.process(message(QUESTION, message_id="m1"))
        conversation = h.store.find_conversation("web", "conv-1")
        assert conversation is not None
        (draft,) = h.pipeline.drafts.pending(conversation.id)
        clock.later(0.1)
        h.pipeline.drafts.send(draft.id, reviewer="chatwoot-user:5")
        clock.later(0.1)
        h.pipeline.process(message(REFUND, message_id="refund-1"))
        assert h.sink.sent[-1].kind == "holding"
        assert prefaced(h.sink.sent[-1].text)


class TestSettings:
    def test_texts_are_read_by_language(self) -> None:
        client = config(disclosure={"en": DISCLOSURE})
        assert client.disclosure_text("en") == DISCLOSURE
        assert client.disclosure_text("es") == DISCLOSURE

    @pytest.mark.parametrize("hours", [0, 0.5, 24, 720])
    def test_the_gap_accepts_zero_to_thirty_days(self, hours: float) -> None:
        assert DeliveryPolicy(disclosure_after_hours=hours).disclosure_after_hours == hours

    @pytest.mark.parametrize("hours", [-1, 721, True, "24", float("nan")])
    def test_the_gap_refuses_anything_else(self, hours: object) -> None:
        with pytest.raises(ConfigError, match="disclosure_after_hours must be a number"):
            DeliveryPolicy(disclosure_after_hours=hours)  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        ("texts", "problem"),
        [
            ({"en": " "}, "delivery.disclosure has an empty text for 'en'"),
            ({"en": "I am a bot.\nReally."}, "delivery.disclosure for 'en' must be one line"),
            (
                {"en": "x" * (MAX_DISCLOSURE + 1)},
                f"delivery.disclosure for 'en' must be at most {MAX_DISCLOSURE} characters",
            ),
        ],
    )
    def test_a_bad_text_is_refused(self, texts: Any, problem: str) -> None:
        with pytest.raises(ConfigError) as caught:
            DeliveryPolicy(disclosure=texts)
        assert problem in caught.value.problems

    def test_a_language_must_be_configured(self) -> None:
        with pytest.raises(ConfigError, match="disclosure has text for unconfigured language 'de'"):
            config(disclosure={"en": DISCLOSURE, "de": "Sie sprechen mit einem Bot."})

    def test_the_default_language_must_have_one_so_no_reply_goes_without(self) -> None:
        with pytest.raises(ConfigError, match=r"delivery\.disclosure needs a text for 'en'"):
            config(disclosure={"es": "Está hablando con un bot."})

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
                "disclosure": {"en": DISCLOSURE, "vi": DISCLOSURE_VI},
                "disclosure_after_hours": 6,
            },
        }
        client = ClientConfig.from_mapping(data)
        assert client.disclosure_text("vi") == DISCLOSURE_VI
        assert client.delivery.disclosure_after_hours == 6
        data["delivery"] = {"disclosure": DISCLOSURE}
        with pytest.raises(ConfigError, match=r"delivery\.disclosure must be a table"):
            ClientConfig.from_mapping(data)
