"""Try a message: the pipeline as a dry run on a typed message.

Intent (the captain, on the console's Responses view): "runs the full pipeline
as a dry run on a typed message, with no send, no store and no audit record,
and shows each step with the knowledge used and the checks".
"""

from __future__ import annotations

import dataclasses

import pytest

from inbox_core.config import DeliveryPolicy
from inbox_core.delivery import DeliveryMode
from inbox_core.guards import SenderFloodGuard
from inbox_core.handlers import HandlerRegistry, HandlerRequest, HandlerResult
from inbox_core.pipeline import UNSTATED_PAYMENT, UNSTATED_PRICE
from inbox_core.testing.fakes import FakeClassifier, signals
from inbox_core.triage import TriageUnavailable
from tests.helpers import message
from tests.test_pipeline import HOLDING, QUESTION, Harness, config, harness


def untouched(h: Harness) -> None:
    """Nothing was sent, held, stored, audited or announced."""
    assert h.sink.sent == []
    assert h.sink.held == []
    assert h.audit.records == []
    assert h.notifier.escalations == []
    # A trial took no conversation id: the first real message is conversation 1.
    first = h.pipeline.process(message("hello", message_id="real-1"))
    assert first.conversation_id == 1


def test_an_answerable_question_shows_the_reply_the_knowledge_and_the_checks() -> None:
    h = harness()
    trial = h.pipeline.try_message(QUESTION)
    assert trial.outcome == "would_send"
    assert trial.tier == "auto_answer"
    assert trial.category == "faq"
    assert "Tuesday to Saturday" in trial.reply
    assert [entry.id for entry in trial.knowledge if entry.used] == ["KB-01"]
    assert trial.checks == ("payments:none", "prices:none")
    untouched(h)


def test_draft_mode_would_hold_and_off_would_hand_off() -> None:
    held = harness(mode="draft").pipeline.try_message(QUESTION)
    assert (held.outcome, held.held_because) == ("would_hold", "draft mode")
    off = harness(mode="off").pipeline.try_message(QUESTION)
    assert (off.outcome, off.reason) == ("would_hand_off", "delivery is off")
    assert off.reply == ""
    asked = harness(mode="off").pipeline.try_message("are you a bot?")
    assert (asked.outcome, asked.identity_answer, asked.reply) == ("would_hand_off", True, "")


def test_a_held_reply_does_not_carry_the_disclosure_line_and_a_sent_one_does() -> None:
    said = {"en": "You are talking to a bot."}
    held = harness(client=config("draft", disclosure=said)).pipeline.try_message(QUESTION)
    sent = harness(client=config("auto", disclosure=said)).pipeline.try_message(QUESTION)
    assert (held.outcome, held.disclosure) == ("would_hold", "")
    assert (sent.outcome, sent.disclosure) == ("would_send", "You are talking to a bot.")


class _Says:
    """A handler that answers with a fixed text, as a model might invent one."""

    name = "says"

    def __init__(self, text: str) -> None:
        self.text = text

    def handle(self, request: HandlerRequest) -> HandlerResult:
        return HandlerResult.reply(self.name, self.text)


@pytest.mark.parametrize(
    ("text", "reason", "tag"),
    [
        ("A tune-up costs $60.", UNSTATED_PRICE, "price:unstated"),
        ("Pay into account 123-456-789 please.", UNSTATED_PAYMENT, "payment:unstated"),
    ],
)
def test_an_invented_price_or_payment_detail_goes_to_the_executive_with_no_reply(
    text: str, reason: str, tag: str
) -> None:
    h = harness(handlers=HandlerRegistry({"faq": _Says(text)}))
    real = harness(handlers=HandlerRegistry({"faq": _Says(text)}))
    real.pipeline.process(message(QUESTION))
    trial = h.pipeline.try_message(QUESTION)
    assert (trial.outcome, trial.tier, trial.reason) == (
        "would_hand_off",
        "needs_executive",
        reason,
    )
    assert tag in trial.tags
    assert [(e.tier, e.reason) for e in real.notifier.escalations] == [(trial.tier, reason)]
    untouched(h)


def test_money_goes_to_a_person_and_no_reply_is_drafted() -> None:
    h = harness(classifier=FakeClassifier(default=signals("faq", money=True)))
    trial = h.pipeline.try_message("I want to pay you 20 dollars")
    assert trial.outcome == "would_hand_off"
    assert trial.tier == "needs_executive"
    assert trial.reason == "mentions money or a commitment"
    assert trial.reply == ""
    untouched(h)


def test_a_model_that_cannot_be_reached_hands_off_and_alerts_nobody() -> None:
    down = FakeClassifier(fail_with=TriageUnavailable("down"))
    h = harness(classifier=down)
    trial = h.pipeline.try_message(QUESTION)
    assert (trial.outcome, trial.reason) == ("would_hand_off", "classifier unavailable")
    assert trial.model_asked is False
    assert trial.confidence is None
    untouched(h)


def test_a_guard_stops_it_before_the_model_is_asked() -> None:
    h = harness()
    trial = h.pipeline.try_message("   ")
    assert trial.guard == "empty_message"
    assert trial.outcome in ("would_drop", "would_hand_off")
    assert h.classifier.calls == 0


def test_are_you_a_bot_is_answered_in_code_without_the_model() -> None:
    h = harness()
    trial = h.pipeline.try_message("are you a bot?")
    assert trial.identity_answer is True
    assert trial.outcome == "would_send"
    assert "Example Bike Workshop" in trial.reply
    assert h.classifier.calls == 0
    untouched(h)


def test_a_category_nobody_answers_would_be_left_alone() -> None:
    h = harness(classifier=FakeClassifier(default=signals("automated")))
    assert h.pipeline.try_message(QUESTION).outcome == "would_skip"


def test_a_trial_does_not_count_toward_the_sender_flood_guard() -> None:
    guard = SenderFloodGuard(max_messages=1)
    h = harness(guards=[guard])
    for _ in range(3):
        assert h.pipeline.try_message(QUESTION).guard == ""
    assert guard.tracked_senders == 0


def test_the_mode_of_the_chosen_inbox_decides_what_would_happen() -> None:
    base = harness().pipeline._config
    client = dataclasses.replace(
        base,
        delivery=DeliveryPolicy(
            mode=DeliveryMode.AUTO,
            auto_languages=frozenset({"en"}),
            holding={"en": HOLDING},
            inboxes={"7": DeliveryMode.DRAFT},
        ),
    )
    h = harness(client=client)
    assert h.pipeline.try_message(QUESTION, inbox="7").outcome == "would_hold"
    assert h.pipeline.try_message(QUESTION).outcome == "would_send"


@pytest.mark.parametrize("language", ["en"])
def test_the_disclosure_line_uses_the_agent_name(language: str) -> None:
    base = harness().pipeline._config
    client = dataclasses.replace(
        base,
        agent=dataclasses.replace(base.agent, name="Mai"),
        delivery=dataclasses.replace(
            base.delivery, disclosure={language: "Hi, I'm {agent}, the workshop assistant, an AI."}
        ),
    )
    trial = harness(client=client).pipeline.try_message(QUESTION)
    assert trial.disclosure == "Hi, I'm Mai, the workshop assistant, an AI."


def test_a_tried_message_reports_the_signals_the_model_raised_for_keeping_as_a_test() -> None:
    """Intent: Keep as a test saves what a sorting test must expect, not only the topic."""
    h = harness(classifier=FakeClassifier(default=signals("faq", asks_for_human=True, money=True)))
    trial = h.pipeline.try_message(QUESTION)
    assert trial.signals == ("expected_asks_for_human", "expected_mentions_money")
    plain = harness().pipeline.try_message(QUESTION)
    assert plain.signals == ()


def test_a_result_below_the_confidence_threshold_is_flagged_unsure_for_keeping() -> None:
    """Intent: Keep as a test must know the model was unsure."""
    sure = harness().pipeline.try_message(QUESTION)
    assert sure.unsure is False
    unsure = harness(
        classifier=FakeClassifier(default=signals("faq", confidence=0.01))
    ).pipeline.try_message(QUESTION)
    assert (unsure.tier, unsure.unsure) == ("needs_admin", True)


def test_a_message_a_person_gets_for_another_reason_is_not_flagged_unsure() -> None:
    """Intent: Keep as a test keeps the answerer the trial got unless only doubt decided it."""
    for kind in (
        signals("faq", confidence=0.01, asks_for_human=True),
        signals("faq", confidence=0.01, money=True),
        signals("faq", confidence=0.01, language="xx"),
    ):
        trial = harness(classifier=FakeClassifier(default=kind)).pipeline.try_message(QUESTION)
        assert trial.unsure is False, kind
