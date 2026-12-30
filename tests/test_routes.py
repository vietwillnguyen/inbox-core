"""Which row of the Who answers table sent a hand-off to a person, and the label that names it."""

from __future__ import annotations

import pytest

from inbox_core.handoff import handoff_labels, route_label
from inbox_core.testing.fakes import FakeClassifier, RecordingHandOff, signals
from inbox_core.triage import deciding_row, escalation_reason
from tests.helpers import bike_config, message
from tests.test_pipeline import QUESTION, harness


def row_of(**flags: object) -> str:
    """The row for a classifier answer on the bicycle workshop's table (threshold 60 percent)."""
    policy = bike_config().triage
    return deciding_row(signals(**flags), policy)  # type: ignore[arg-type]


class TestTheDecidingRow:
    @pytest.mark.parametrize(
        ("flags", "row"),
        [
            ({"category": "refund"}, "topic:refund"),
            ({"category": "faq", "money": True}, "rule:money"),
            ({"category": "booking", "asks_for_human": True}, "rule:person"),
            ({"category": "faq", "confidence": 0.3}, "rule:unsure"),
            ({"category": "booking"}, "topic:booking"),
            ({"category": "faq", "language": "es", "confidence": 0.9}, "topic:faq"),
        ],
    )
    def test_the_row_is_the_one_the_reason_names(self, flags: dict[str, object], row: str) -> None:
        assert row_of(**flags) == row

    def test_a_senior_topic_is_its_own_row_even_when_money_is_mentioned(self) -> None:
        # derive_tier settles a needs_executive topic before it looks at money.
        assert row_of(category="refund", money=True) == "topic:refund"

    def test_money_wins_over_asking_for_a_person_and_over_unsure(self) -> None:
        assert (
            row_of(category="faq", money=True, asks_for_human=True, confidence=0.1) == "rule:money"
        )

    def test_a_language_a_person_answers_is_filed_under_the_topic_not_unsure(self) -> None:
        # escalation_reason names the language before confidence, so the row follows it.
        policy = bike_config(person_languages=("es",)).triage
        given = signals("faq", language="es", confidence=0.3)
        assert escalation_reason(given, policy) == "language es is handled by a person"
        assert deciding_row(given, policy) == "topic:faq"

    def test_asking_for_a_person_wins_over_unsure(self) -> None:
        assert row_of(category="faq", asks_for_human=True, confidence=0.1) == "rule:person"

    @pytest.mark.parametrize(
        ("flags", "reason", "row"),
        [
            ({"category": "faq", "money": True}, "mentions money or a commitment", "rule:money"),
            (
                {"category": "faq", "asks_for_human": True},
                "the sender asked for a person",
                "rule:person",
            ),
            (
                {"category": "faq", "confidence": 0.3},
                "confidence 0.30 below threshold 0.60",
                "rule:unsure",
            ),
        ],
    )
    def test_the_row_is_the_one_whose_reason_is_given(
        self, flags: dict[str, object], reason: str, row: str
    ) -> None:
        policy = bike_config().triage
        given = signals(**flags)  # type: ignore[arg-type]
        assert escalation_reason(given, policy) == reason
        assert deciding_row(given, policy) == row


class TestTheLabel:
    def test_a_topic_and_a_rule_row_can_never_share_a_label(self) -> None:
        assert route_label("topic:money") == "route-topic-money"
        assert route_label("rule:money") == "route-rule-money"

    @pytest.mark.parametrize(
        "row", ["", "topic:", "other:faq", "topic:Has Space", "topic:" + "a" * 60]
    )
    def test_a_row_that_cannot_be_a_label_has_none(self, row: str) -> None:
        assert route_label(row) is None

    def test_the_row_label_follows_the_category_label(self) -> None:
        assert handoff_labels("hand_off", "faq", classifier_unavailable=True, row="rule:money") == (
            "handoff",
            "faq",
            "route-rule-money",
            "classifier-unavailable",
        )

    def test_no_row_adds_none(self) -> None:
        assert handoff_labels("hand_off", "faq", classifier_unavailable=False) == ("handoff", "faq")


class TestThePipelineLabelsTheRowThatDecided:
    def labels(self, **flags: object) -> tuple[str, ...]:
        actions = RecordingHandOff()
        h = harness(
            classifier=FakeClassifier(default=signals(**flags)),  # type: ignore[arg-type]
            handoff_actions=actions,
        )
        h.pipeline.process(message(QUESTION))
        request = next(r for step, r in actions.calls if step == "add_internal_note")
        return request.labels

    def test_money_in_an_answerable_topic_is_the_money_row(self) -> None:
        assert self.labels(category="faq", money=True) == (
            "handoff",
            "faq",
            "route-rule-money",
        )

    def test_asking_for_a_person_is_its_row(self) -> None:
        assert self.labels(category="faq", asks_for_human=True)[-1] == "route-rule-person"

    def test_an_unsure_model_is_its_row(self) -> None:
        assert self.labels(category="faq", confidence=0.2)[-1] == "route-rule-unsure"

    def test_a_topic_a_person_answers_is_its_own_row(self) -> None:
        assert self.labels(category="booking")[-1] == "route-topic-booking"

    def test_a_message_the_knowledge_cannot_answer_is_the_unsure_row(self) -> None:
        actions = RecordingHandOff()
        h = harness(handoff_actions=actions)
        h.pipeline.process(message("Do you repair unicycles made of titanium?"))
        (request,) = [r for step, r in actions.calls if step == "add_labels"]
        assert request.labels == ("handoff", "faq", "route-rule-unsure")

    def test_a_held_draft_is_its_topics_row(self) -> None:
        actions = RecordingHandOff()
        h = harness(mode="draft", handoff_actions=actions)
        h.pipeline.process(message(QUESTION))
        assert actions.calls[0][1].labels == ("draft-pending", "faq", "route-topic-faq")
