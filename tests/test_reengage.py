"""The identity answer and stepping back in after an unanswered hand-off, in the pipeline."""

from __future__ import annotations

import dataclasses
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from inbox_core.config import ClientConfig
from inbox_core.crypto import FieldCipher
from inbox_core.messages import OutboundReply
from inbox_core.store.memory import InMemoryConversationStore
from inbox_core.testing.fakes import FakeClassifier, RecordingSink, signals
from tests.helpers import bike_config, message
from tests.test_pipeline import HOLDING, QUESTION, Harness, config, harness

REFUND = "I want my money back"


class Clock:
    """Aware UTC time that a test moves forward."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def later(self, hours: float) -> None:
        self.now += timedelta(hours=hours)


def stepping(
    clock: Clock,
    *,
    sees: bool = True,
    mode: str = "auto",
    client: ClientConfig | None = None,
    **delivery: Any,
) -> Harness:
    """A pipeline whose channel reports person replies, over a store on ``clock``."""
    store = InMemoryConversationStore(
        cipher=FieldCipher({"k1": secrets.token_bytes(32)}, "k1"), clock=clock
    )
    classifier = FakeClassifier(
        by_message={"refund-1": signals("refund"), "refund-2": signals("refund")},
        default=signals("faq"),
    )
    return harness(
        classifier=classifier,
        store=store,
        client=client or config(mode, max_bot_replies_per_conversation=5, **delivery),
        sees_person_replies=sees,
        clock=clock,
    )


def hand_off(h: Harness) -> None:
    assert h.pipeline.process(message(REFUND, message_id="refund-1")).decision == "handed_off"
    assert [r.text for r in h.sink.sent] == [HOLDING]


class TestTheIdentityQuestion:
    def test_it_is_answered_without_the_classifier(self) -> None:
        h = harness()
        record = h.pipeline.process(message("Are you a bot?"))
        assert (record.decision, record.handler, record.category) == (
            "answered",
            "identity",
            "identity",
        )
        assert (record.tier, record.classifier, record.tags) == (
            "auto_answer",
            "identity",
            ("identity:en",),
        )
        assert h.classifier.calls == 0
        (reply,) = h.sink.sent
        assert reply.kind == "identity"
        assert "automated assistant for Example Bike Workshop" in reply.text
        assert h.notifier.escalations == []

    def test_in_vietnamese_it_is_answered_in_vietnamese(self) -> None:
        h = harness()
        record = h.pipeline.process(message("bạn là AI à"))
        assert record.tags == ("identity:vi",)
        assert "trợ lý tự động" in h.sink.sent[0].text

    def test_it_is_sent_in_draft_mode_like_the_holding_message(self) -> None:
        h = harness(mode="draft")
        assert h.pipeline.process(message("is this a real person?")).decision == "answered"
        assert len(h.sink.sent) == 1
        assert h.sink.held == []

    def test_with_delivery_off_a_person_is_told_instead(self) -> None:
        h = harness(mode="off")
        record = h.pipeline.process(message("are you an AI"))
        assert (record.decision, record.reason) == ("handed_off", "delivery is off")
        assert h.sink.sent == []
        assert len(h.notifier.escalations) == 1

    def test_the_per_conversation_reply_cap_does_not_stop_it(self) -> None:
        h = harness()
        assert h.pipeline.process(message(QUESTION, message_id="m1")).decision == "answered"
        record = h.pipeline.process(message("are you a bot", message_id="m2"))
        assert record.decision == "answered"
        assert h.sink.sent[-1].kind == "identity"

    def test_a_question_after_it_is_still_answered_under_a_cap_of_one(self) -> None:
        # Intent (docs/design.md, "The identity question"): the identity answer is not
        # counted against max_bot_replies_per_conversation, so it does not use up the one reply.
        h = harness(client=config("auto", max_bot_replies_per_conversation=1))
        assert h.pipeline.process(message("Are you a bot?", message_id="m1")).decision == (
            "answered"
        )
        record = h.pipeline.process(message(QUESTION, message_id="m2"))
        assert (record.decision, record.handler) == ("answered", "grounded_answer")
        assert [r.kind for r in h.sink.sent] == ["identity", "grounded_answer"]

    def test_a_send_cap_holds_it_for_a_person(self) -> None:
        h = harness(client=config("auto", daily_send_cap=1, max_bot_replies_per_conversation=3))
        assert h.pipeline.process(message(QUESTION, message_id="m1")).decision == "answered"
        record = h.pipeline.process(message("are you a bot", message_id="m2"))
        assert (record.decision, record.held_because) == ("answer_held", "daily cap reached")
        assert h.sink.held[-1].kind == "identity"

    def test_a_failed_send_hands_off(self) -> None:
        class Refusing(RecordingSink):
            def send_to_public(self, reply: OutboundReply) -> str | None:
                raise ConnectionError("down")

        h = harness(sink=Refusing())
        record = h.pipeline.process(message("are you a bot"))
        assert (record.decision, record.reason) == (
            "handed_off",
            "delivery failed (ConnectionError)",
        )

    def test_a_conversation_a_person_has_is_left_to_them(self) -> None:
        h = harness(classifier=FakeClassifier(default=signals("refund")))
        h.pipeline.process(message(REFUND, message_id="m1"))
        record = h.pipeline.process(message("are you a bot", message_id="m2"))
        assert record.decision == "left_for_person"

    def test_a_question_with_more_in_it_is_triaged(self) -> None:
        h = harness()
        h.pipeline.process(message("Are you a bot? What are your opening hours on Saturday?"))
        assert h.classifier.calls == 1


class TestSteppingBackIn:
    def test_after_the_quiet_period_a_question_is_answered_and_the_hand_off_stays(self) -> None:
        clock = Clock()
        h = stepping(clock)
        hand_off(h)
        clock.later(12)
        record = h.pipeline.process(message(QUESTION, message_id="m2"))
        assert (record.decision, record.tags[-1]) == ("answered", "reengaged")
        assert h.pipeline.is_paused("web", "conv-1")
        clock.later(0.1)
        again = h.pipeline.process(message(QUESTION, message_id="m3"))
        assert (again.decision, again.tags[-1]) == ("answered", "reengaged")

    def test_under_the_default_reply_cap_a_stepped_in_question_is_answered_once(self) -> None:
        # Intent (docs/design.md, "Stepping back in after an unanswered hand-off"): what the
        # assistant's rules can answer is answered, under the default cap of one reply too. The
        # holding message is fixed text, not an answer, so the stepped-in answer is that reply.
        clock = Clock()
        h = stepping(clock, client=config("auto"))
        hand_off(h)
        clock.later(13)
        record = h.pipeline.process(message(QUESTION, message_id="m2"))
        assert (record.decision, record.handler, record.tags[-1]) == (
            "answered",
            "grounded_answer",
            "reengaged",
        )
        assert h.pipeline.is_paused("web", "conv-1")
        clock.later(0.1)
        capped = h.pipeline.process(message(QUESTION, message_id="m3"))
        assert (capped.decision, capped.reason) == (
            "handed_off",
            "nobody replied within 12 hours of the hand-off; "
            "bot reply cap reached (1 per conversation)",
        )
        assert [r.kind for r in h.sink.sent] == ["holding", "grounded_answer", "still_waiting"]

    def test_under_the_default_reply_cap_the_still_waiting_note_leaves_the_reply(self) -> None:
        # Intent (docs/design.md, "Stepping back in after an unanswered hand-off"): the
        # still-waiting note is fixed text too, so a question in the next quiet period is answered.
        clock = Clock()
        h = stepping(clock, client=config("auto"))
        hand_off(h)
        clock.later(13)
        assert h.pipeline.process(message(REFUND, message_id="refund-2")).decision == "handed_off"
        clock.later(13)
        record = h.pipeline.process(message(QUESTION, message_id="m3"))
        assert (record.decision, record.handler) == ("answered", "grounded_answer")
        assert [r.kind for r in h.sink.sent] == ["holding", "still_waiting", "grounded_answer"]

    def test_a_stepped_in_answer_leaves_the_hand_off_for_reminders(self) -> None:
        clock = Clock()
        h = stepping(clock)
        hand_off(h)
        handed_off_at = clock.now
        clock.later(13)
        h.pipeline.process(message(QUESTION, message_id="m2"))
        h.pipeline.process(message("are you a bot?", message_id="m3"))
        waiting = h.store.paused_before(handed_off_at + timedelta(minutes=1))
        assert [(c.thread_key, c.status) for c in waiting] == [("conv-1", "paused_handoff")]
        assert h.store.paused_before(handed_off_at - timedelta(minutes=1)) == ()

    def test_what_would_be_handed_off_gets_the_still_waiting_note_once(self) -> None:
        clock = Clock()
        h = stepping(clock)
        hand_off(h)
        clock.later(13)
        record = h.pipeline.process(message(REFUND, message_id="refund-2"))
        assert record.decision == "handed_off"
        assert record.reason == (
            "nobody replied within 12 hours of the hand-off; executive category refund"
        )
        assert record.tags == ("reengaged",)
        assert h.sink.sent[-1].kind == "still_waiting"
        assert h.sink.sent[-1].text.startswith("We have not forgotten you.")
        assert len(h.notifier.escalations) == 2
        # A new quiet period starts with the new hand-off.
        clock.later(11)
        assert h.pipeline.process(message(QUESTION, message_id="m3")).decision == (
            "left_for_person"
        )
        clock.later(1)
        assert h.pipeline.process(message(QUESTION, message_id="m4")).decision == "answered"

    def test_the_note_is_in_the_visitors_language(self) -> None:
        clock = Clock()
        vietnamese = dataclasses.replace(
            bike_config(languages={"en": "English", "vi": "Vietnamese"}),
            delivery=config("auto", max_bot_replies_per_conversation=5).delivery,
        )
        h = stepping(clock, client=vietnamese)
        h.classifier.by_message = {
            "refund-1": signals("refund"),
            "vi-1": signals("other", language="vi"),
            "es-1": signals("other", language="es"),
        }
        hand_off(h)
        clock.later(13)
        h.pipeline.process(message("bạn ơi", message_id="vi-1"))
        assert h.sink.sent[-1].text.startswith("Chúng tôi chưa quên bạn đâu.")
        clock.later(13)
        # Spanish is not this client's: the default language's note.
        h.pipeline.process(message("hola?", message_id="es-1"))
        assert h.sink.sent[-1].text.startswith("We have not forgotten you.")

    def test_a_person_who_replied_keeps_it(self) -> None:
        clock = Clock()
        h = stepping(clock)
        hand_off(h)
        clock.later(1)
        h.pipeline.person_replied("web", "conv-1", "sender", message_id="agent-1")
        clock.later(30)
        assert h.pipeline.process(message(QUESTION, message_id="m2")).decision == (
            "left_for_person"
        )
        assert len(h.sink.sent) == 1

    def test_a_channel_that_cannot_see_person_replies_never_steps_in(self) -> None:
        clock = Clock()
        h = stepping(clock, sees=False)
        hand_off(h)
        clock.later(48)
        assert h.pipeline.process(message(QUESTION, message_id="m2")).decision == (
            "left_for_person"
        )

    def test_zero_hours_is_off(self) -> None:
        clock = Clock()
        h = stepping(clock, reengage_after_hours=0)
        hand_off(h)
        clock.later(48)
        assert h.pipeline.process(message(QUESTION, message_id="m2")).decision == (
            "left_for_person"
        )

    def test_a_retry_after_a_failed_notification_does_not_repeat_the_note(self) -> None:
        clock = Clock()
        h = stepping(clock)
        hand_off(h)
        clock.later(13)
        h.notifier.fail = True
        first = h.pipeline.process(message(REFUND, message_id="refund-2"))
        assert first.decision == "incomplete"
        assert h.sink.sent[-1].kind == "still_waiting"
        h.notifier.fail = False
        clock.later(0.1)
        again = h.pipeline.process(message(REFUND, message_id="refund-2"))
        assert (again.decision, again.tags) == ("handed_off", ("reengaged",))
        assert [r.kind for r in h.sink.sent] == ["holding", "still_waiting"]

    def test_the_identity_question_steps_in_too(self) -> None:
        clock = Clock()
        h = stepping(clock)
        hand_off(h)
        clock.later(12.5)
        record = h.pipeline.process(message("are you a real person?", message_id="m2"))
        assert (record.decision, record.tags) == ("answered", ("identity:en", "reengaged"))
        assert h.pipeline.is_paused("web", "conv-1")
