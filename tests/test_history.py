"""The conversation so far: read for the classifier and the answer, and the hand-off after a miss.

The intent is the captain's (H-3): the assistant reads the conversation so far
(a bounded number of earlier messages, their text never logged), so a follow-up
is understood and an earlier answer is not repeated; it hands off to a person
after one answer that did not land (the customer says it did not help,
rephrases the same question, or asks for a person); a backstop cap only stops
loops; and the hand-off is decided in code from the client's category table
while the model only reports signals. Made-up organisations and words only.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

from inbox_core.adapters.jev import JevClassifier, build_questions
from inbox_core.adapters.litellm import LiteLLMClassifier, LiteLLMGenerator
from inbox_core.config import (
    MAX_BACKSTOP_REPLIES,
    ClientConfig,
    ConfigError,
    DeliveryPolicy,
    HistoryPolicy,
)
from inbox_core.handlers import (
    ExtractiveGenerator,
    GenerationRequest,
    GroundedAnswer,
    HandlerRegistry,
    HandlerRequest,
    HandlerResult,
)
from inbox_core.history import HistoryUnavailable, bound_turns, has_earlier_answer
from inbox_core.knowledge import InMemoryRetriever, KnowledgeEntry
from inbox_core.messages import HistoryTurn, IncomingMessage
from inbox_core.pipeline import HISTORY_UNAVAILABLE
from inbox_core.prompts import (
    EARLIER_MESSAGES_RULE,
    classifier_input,
    follow_up_asked,
    render_answer_instructions,
    render_triage_prompts,
)
from inbox_core.testing.fakes import FakeClassifier, signals
from inbox_core.testing.logs import attached_caplog
from inbox_core.triage import (
    TriageSignals,
    decide,
    derive_tier,
    escalation_reason,
    signals_from_payload,
)
from tests.helpers import bike_config, message
from tests.test_pipeline import HOLDING, Harness, config, harness, registry

ASKED = "What time do you open on Saturday?"
ANSWER = "We are open Tuesday to Saturday, 9am to 6pm."
CUSTOMER = HistoryTurn("customer", ASKED)
ASSISTANT = HistoryTurn("assistant", ANSWER)
TURNS = (CUSTOMER, ASSISTANT)


def reading(turns: int = 4, max_chars: int = 120, **delivery: Any) -> ClientConfig:
    """The pipeline tests' client, reading ``turns`` earlier messages."""
    base = config("auto", **{"max_bot_replies_per_conversation": 5, **delivery})
    return dataclasses.replace(base, history=HistoryPolicy(turns=turns, max_chars=max_chars))


def with_history(**kwargs: Any) -> ClientConfig:
    return dataclasses.replace(bike_config(), history=HistoryPolicy(**kwargs))


def flagged(*, says_unhelpful: bool = False, repeats_question: bool = False) -> TriageSignals:
    return dataclasses.replace(
        signals("faq"), says_unhelpful=says_unhelpful, repeats_question=repeats_question
    )


class TestBoundTurns:
    def test_the_last_turns_are_kept_oldest_first(self) -> None:
        turns = [HistoryTurn("customer", f"question {n}") for n in range(6)]
        kept = bound_turns(turns, limit=3, max_chars=100)
        assert [turn.text for turn in kept] == ["question 3", "question 4", "question 5"]

    def test_a_long_turn_is_cut_to_the_limit_and_says_so(self) -> None:
        kept = bound_turns([HistoryTurn("customer", "word " * 100)], limit=2, max_chars=50)
        assert len(kept[0].text) == 50
        assert kept[0].text.endswith("...")

    def test_a_turn_with_no_words_never_takes_a_place(self) -> None:
        turns = [HistoryTurn("customer", "Is the hall open?"), HistoryTurn("customer", "  \n ")]
        assert [t.text for t in bound_turns(turns, limit=1, max_chars=100)] == ["Is the hall open?"]

    def test_no_turns_are_wanted_with_a_zero_limit(self) -> None:
        assert bound_turns(TURNS, limit=0, max_chars=100) == ()

    def test_only_an_assistant_turn_counts_as_an_earlier_answer(self) -> None:
        assert has_earlier_answer(TURNS)
        assert not has_earlier_answer((CUSTOMER, HistoryTurn("staff", "We are open on Saturday.")))
        assert not has_earlier_answer(())


class TestTheClientsPolicy:
    def test_a_client_reads_no_history_unless_it_says_so(self) -> None:
        assert not bike_config().history.enabled
        assert bike_config().history.turns == 0

    def test_the_history_table_is_read(self, tmp_path: Any) -> None:
        from inbox_core.config import load_config

        path = tmp_path / "client.toml"
        path.write_text(
            """
[organisation]
name = "Example Bike Workshop"
summary = "a made-up bicycle repair workshop"
[triage]
confidence_threshold = 0.6
fallback_category = "other"
[triage.languages]
en = "English"
[[triage.categories]]
name = "other"
description = "anything"
[history]
turns = 8
max_chars = 250
""",
            encoding="utf-8",
        )
        assert load_config(path).history == HistoryPolicy(turns=8, max_chars=250)

    @pytest.mark.parametrize(
        "values",
        [{"turns": 21}, {"turns": -1}, {"turns": True}, {"max_chars": 10}, {"max_chars": 5000}],
    )
    def test_numbers_out_of_range_are_refused(self, values: dict[str, Any]) -> None:
        with pytest.raises(ConfigError):
            HistoryPolicy(**values)

    def test_with_history_the_reply_cap_is_only_a_backstop(self) -> None:
        over = DeliveryPolicy(max_bot_replies_per_conversation=MAX_BACKSTOP_REPLIES + 1)
        with pytest.raises(ConfigError, match="backstop"):
            dataclasses.replace(bike_config(), delivery=over, history=HistoryPolicy(turns=4))

    def test_without_history_the_cap_is_left_as_the_client_set_it(self) -> None:
        over = DeliveryPolicy(max_bot_replies_per_conversation=25)
        assert dataclasses.replace(bike_config(), delivery=over).delivery is over

    def test_the_cap_stays_one_unless_a_client_sets_it(self) -> None:
        assert DeliveryPolicy().max_bot_replies_per_conversation == 1


class TestTheSignalsDecideTheHandOff:
    """The model reports; ``derive_tier`` decides, from the client's category table."""

    policy = bike_config().triage

    @pytest.mark.parametrize("flag", ["says_unhelpful", "repeats_question"])
    def test_an_answer_that_did_not_land_hands_an_answerable_message_to_a_person(
        self, flag: str
    ) -> None:
        assert derive_tier(flagged(), self.policy) == "auto_answer"
        assert derive_tier(flagged(**{flag: True}), self.policy) == "needs_admin"

    @pytest.mark.parametrize("flag", ["says_unhelpful", "repeats_question"])
    def test_an_executive_category_is_never_talked_down_by_it(self, flag: str) -> None:
        found = dataclasses.replace(
            signals("refund"),
            says_unhelpful=flag == "says_unhelpful",
            repeats_question=flag == "repeats_question",
        )
        assert derive_tier(found, self.policy) == "needs_executive"

    def test_money_in_the_follow_up_still_goes_to_a_senior_person(self) -> None:
        found = dataclasses.replace(signals("faq", money=True), says_unhelpful=True)
        assert derive_tier(found, self.policy) == "needs_executive"

    def test_a_skipped_category_stays_skipped(self) -> None:
        found = dataclasses.replace(signals("automated"), says_unhelpful=True)
        assert derive_tier(found, self.policy) == "skip"

    def test_each_reason_says_what_happened_and_nothing_the_sender_wrote(self) -> None:
        unhelpful = escalation_reason(flagged(says_unhelpful=True), self.policy)
        again = escalation_reason(flagged(repeats_question=True), self.policy)
        assert unhelpful == "the sender says the earlier answer did not help"
        assert again == "the sender asked again what the assistant already answered"

    def test_the_signals_travel_with_the_decision_and_into_its_record(self) -> None:
        decision = decide(flagged(says_unhelpful=True, repeats_question=True), self.policy)
        assert decision.tier == "needs_admin"
        assert decision.signals().as_record()["says_unhelpful"] is True
        assert decision.signals().as_record()["repeats_question"] is True
        assert "says_unhelpful" not in signals("faq").as_record()


class TestReadingTheModelsAnswer:
    policy = bike_config().triage

    def payload(self, **extra: Any) -> dict[str, Any]:
        return {
            "category": "faq",
            "language": "en",
            "confidence": 0.9,
            "asks_for_human": False,
            "mentions_money_or_commitment": False,
            **extra,
        }

    def read(self, payload: object, *, follow_up: bool) -> TriageSignals:
        return signals_from_payload(
            payload, self.policy, classifier="fake", message_id="m-1", follow_up=follow_up
        )

    def test_the_two_signals_are_read_when_they_were_asked(self) -> None:
        found = self.read(self.payload(says_unhelpful=True, repeats_question=False), follow_up=True)
        assert (found.says_unhelpful, found.repeats_question) == (True, False)

    def test_a_missing_or_non_boolean_answer_is_unavailable_not_a_guess(self) -> None:
        from inbox_core.triage import TriageUnavailable

        with pytest.raises(TriageUnavailable, match="says_unhelpful"):
            self.read(self.payload(), follow_up=True)
        with pytest.raises(TriageUnavailable, match="repeats_question"):
            self.read(self.payload(says_unhelpful=False, repeats_question="no"), follow_up=True)

    def test_a_model_that_volunteers_them_unasked_is_not_believed(self) -> None:
        found = self.read(self.payload(says_unhelpful=True, repeats_question=True), follow_up=False)
        assert (found.says_unhelpful, found.repeats_question) == (False, False)


class TestWhatTheModelsAreShown:
    def test_a_classifier_sees_no_earlier_messages_when_there_are_none(self) -> None:
        assert set(classifier_input(message(ASKED))) == {"subject", "body"}

    def test_a_classifier_sees_who_said_what_in_order(self) -> None:
        shown = classifier_input(dataclasses.replace(message("And on Sunday?"), history=TURNS))
        assert shown["earlier_messages"] == [
            {"from": "sender", "text": ASKED},
            {"from": "assistant", "text": ANSWER},
        ]

    def test_the_follow_up_questions_are_asked_only_after_an_answer_of_the_assistants(self) -> None:
        assert follow_up_asked(dataclasses.replace(message("x"), history=TURNS))
        assert not follow_up_asked(dataclasses.replace(message("x"), history=(CUSTOMER,)))
        assert not follow_up_asked(message("x"))

    def test_the_instructions_name_the_follow_up_questions_only_for_a_client_with_history(
        self,
    ) -> None:
        plain = render_triage_prompts(bike_config())
        reads = render_triage_prompts(with_history(turns=4))
        assert plain.says_unhelpful == plain.repeats_question == ""
        assert "says_unhelpful:" not in plain.system
        assert "says_unhelpful:" in reads.system
        assert "repeats_question:" in reads.system
        assert "earlier_messages" in reads.system

    def test_the_answer_rules_hold_the_earlier_messages_to_context_only(self) -> None:
        plain = render_answer_instructions(bike_config(), "en")
        earlier = render_answer_instructions(bike_config(), "en", earlier=True)
        assert EARLIER_MESSAGES_RULE not in plain
        assert EARLIER_MESSAGES_RULE in earlier
        assert "not facts" in earlier
        assert "never repeat a whole earlier reply" in EARLIER_MESSAGES_RULE
        assert "nothing new" not in EARLIER_MESSAGES_RULE
        assert "only when the context cannot answer" in EARLIER_MESSAGES_RULE


def classifier_over(config: ClientConfig, answers: dict[str, Any]) -> tuple[Any, list[Any]]:
    calls: list[dict[str, Any]] = []

    def completion(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"choices": [{"message": {"content": json.dumps(answers)}}]}

    return (
        LiteLLMClassifier(config, model="gemini/test", completion=completion, api_key="k"),
        calls,
    )


BASE_ANSWER = {
    "category": "faq",
    "language": "en",
    "confidence": 0.9,
    "asks_for_human": False,
    "mentions_money_or_commitment": False,
}


class TestTheLiteLLMAdapters:
    follow_up = dataclasses.replace(message("That did not help."), history=TURNS)

    def test_the_schema_asks_the_follow_up_questions_after_an_answer(self) -> None:
        classifier, calls = classifier_over(
            with_history(turns=4),
            {**BASE_ANSWER, "says_unhelpful": True, "repeats_question": False},
        )
        found = classifier.classify(self.follow_up)
        schema = calls[0]["response_format"]["json_schema"]["schema"]
        assert {"says_unhelpful", "repeats_question"} <= set(schema["required"])
        assert found.says_unhelpful
        assert not found.repeats_question
        shown = json.loads(calls[0]["messages"][1]["content"])
        assert [turn["from"] for turn in shown["earlier_messages"]] == ["sender", "assistant"]

    def test_the_schema_leaves_them_out_before_any_answer_of_the_assistants(self) -> None:
        classifier, calls = classifier_over(with_history(turns=4), BASE_ANSWER)
        classifier.classify(dataclasses.replace(message("Hello"), history=(CUSTOMER,)))
        schema = calls[0]["response_format"]["json_schema"]["schema"]
        assert "says_unhelpful" not in schema["properties"]

    def test_a_client_that_reads_no_history_is_asked_nothing_new(self) -> None:
        classifier, calls = classifier_over(bike_config(), BASE_ANSWER)
        found = classifier.classify(self.follow_up)
        assert (
            "says_unhelpful"
            not in calls[0]["response_format"]["json_schema"]["schema"]["properties"]
        )
        assert not found.says_unhelpful

    def test_an_unavailable_classifier_names_no_earlier_message(self) -> None:
        def failing(**kwargs: Any) -> Any:
            raise RuntimeError(f"echo {kwargs['messages'][1]['content']}")

        classifier = LiteLLMClassifier(
            with_history(turns=4), model="gemini/test", completion=failing
        )
        with pytest.raises(Exception) as caught:  # noqa: PT011 - the type is TriageUnavailable
            classifier.classify(self.follow_up)
        assert ANSWER not in str(caught.value)
        assert ASKED not in str(caught.value)

    def test_the_generator_gets_the_conversation_so_far_in_its_user_message(self) -> None:
        calls: list[dict[str, Any]] = []

        def completion(**kwargs: Any) -> dict[str, Any]:
            calls.append(kwargs)
            return {"choices": [{"message": {"content": "Closed on Sundays."}}]}

        entry = KnowledgeEntry("KB-01", "Opening hours", ANSWER)
        request = GenerationRequest(
            question="And on Sunday?",
            subject="",
            passages=tuple(InMemoryRetriever([entry]).search("opening hours", limit=3)),
            language="en",
            language_name="English",
            instructions="rules",
            history=TURNS,
        )
        LiteLLMGenerator(model="gemini/test", completion=completion).generate(request)
        user = calls[0]["messages"][-1]
        assert user["role"] == "user"
        assert user["content"] == (
            f"Earlier messages, oldest first:\nSender: {ASKED}\nAssistant: {ANSWER}"
            "\n\nLatest message:\nAnd on Sunday?"
        )

    def test_jev_is_asked_the_two_questions_for_a_follow_up_only(self) -> None:
        client = ScriptedJev()
        classifier = JevClassifier(with_history(turns=4), client)
        found = classifier.classify(self.follow_up)
        assert {"says_unhelpful", "repeats_question"} <= set(client.questions[-1])
        assert found.says_unhelpful
        classifier.classify(message("Hello"))
        assert "says_unhelpful" not in client.questions[-1]
        assert "says_unhelpful" not in build_questions(bike_config(), follow_up=True)


@dataclass
class ScriptedJev:
    """A Jev client that answers every question yes except the person one."""

    questions: list[dict[str, Any]] = field(default_factory=list)

    def system_one(self, *, state: Any, questions: dict[str, Any], model: str) -> Any:
        self.questions.append(questions)

        asked = [name for name in questions if name not in ("category", "language")]
        return SimpleNamespace(
            choices={
                "category": SimpleNamespace(choice="faq", confidence=0.9),
                "language": SimpleNamespace(choice="en", confidence=0.9),
            },
            nouls={
                name: SimpleNamespace(
                    noul=0.0 if name in ("asks_for_human", "mentions_money_or_commitment") else 1.0
                )
                for name in asked
            },
        )


@dataclass
class ScriptedHistory:
    """A history reader that returns a fixed list, or raises, and counts its calls."""

    turns: Sequence[HistoryTurn] = ()
    fail: BaseException | None = None
    asked: list[str] = field(default_factory=list)

    def earlier(self, message: IncomingMessage) -> Sequence[HistoryTurn]:
        self.asked.append(message.provider_message_id)
        if self.fail is not None:
            raise self.fail
        return self.turns


@dataclass
class Seeing:
    """A classifier and a handler that keep the history each was given."""

    classifier: FakeClassifier
    given_to_classifier: list[tuple[HistoryTurn, ...]] = field(default_factory=list)
    given_to_handler: list[tuple[HistoryTurn, ...]] = field(default_factory=list)

    def classify(self, incoming: IncomingMessage) -> TriageSignals:
        self.given_to_classifier.append(incoming.history)
        return self.classifier.classify(incoming)

    @property
    def name(self) -> str:
        return "seeing"

    def handle(self, request: HandlerRequest) -> HandlerResult:
        self.given_to_handler.append(request.message.history)
        return HandlerResult.reply("grounded_answer", "We open at nine on Saturday.")


def pipeline_with(
    reader: ScriptedHistory | None,
    classifier: FakeClassifier | Seeing,
    *,
    client: ClientConfig | None = None,
    handlers: HandlerRegistry | None = None,
) -> Harness:
    return harness(
        client=client or reading(),
        classifier=classifier,
        handlers=handlers,
        history=reader,
    )


class TestThePipelineReadsTheConversationSoFar:
    def test_the_classifier_and_the_handler_are_given_it_so_a_follow_up_is_understood(self) -> None:
        seeing = Seeing(FakeClassifier(default=signals("faq")))
        h = pipeline_with(
            ScriptedHistory(TURNS),
            seeing,
            handlers=HandlerRegistry({"faq": seeing}),
        )
        record = h.pipeline.process(message("And on Sunday?"))
        assert record.decision == "answered"
        assert seeing.given_to_classifier == [TURNS]
        assert seeing.given_to_handler == [TURNS]

    def test_only_the_bounded_number_of_turns_reaches_a_model(self) -> None:
        many = tuple(HistoryTurn("customer", f"earlier question {n}") for n in range(30))
        seeing = Seeing(FakeClassifier(default=signals("faq")))
        h = pipeline_with(
            ScriptedHistory(many),
            seeing,
            client=reading(turns=3, max_chars=60),
            handlers=HandlerRegistry({"faq": seeing}),
        )
        record = h.pipeline.process(message("And on Sunday?"))
        assert [t.text for t in seeing.given_to_classifier[0]] == [
            "earlier question 27",
            "earlier question 28",
            "earlier question 29",
        ]
        assert (record.history_turns, record.history_answers) == (3, 0)

    def test_a_holding_message_is_not_an_earlier_answer(self) -> None:
        """A hand-off nobody answered must not make the visitor's next message a repeat."""
        seeing = Seeing(FakeClassifier(default=signals("faq")))
        sent = (CUSTOMER, HistoryTurn("assistant", HOLDING))
        h = pipeline_with(ScriptedHistory(sent), seeing, handlers=HandlerRegistry({"faq": seeing}))
        record = h.pipeline.process(message("And on Sunday?"))
        assert (record.history_turns, record.history_answers) == (1, 0)
        assert seeing.given_to_classifier == [(CUSTOMER,)]
        assert not follow_up_asked(
            dataclasses.replace(message("x"), history=seeing.given_to_classifier[0])
        )

    def test_the_identity_answer_and_a_disclosed_holding_message_are_not_answers_either(
        self,
    ) -> None:
        line = "You are talking to an automated assistant."
        client = reading(disclosure={"en": line})
        sent = (
            HistoryTurn("assistant", client.identity_text("en")),
            HistoryTurn("assistant", f"{line}\n\n{HOLDING}"),
            HistoryTurn("assistant", f"{line}\n\n{ANSWER}"),
        )
        h = pipeline_with(
            ScriptedHistory(sent), FakeClassifier(default=signals("faq")), client=client
        )
        record = h.pipeline.process(message("And on Sunday?"))
        assert (record.history_turns, record.history_answers) == (1, 1)

    def test_a_short_fixed_text_never_hides_a_real_answer_that_ends_with_it(self) -> None:
        client = reading(holding={"en": "Thank you."})
        sent = (
            HistoryTurn("assistant", "Thank you."),
            HistoryTurn("assistant", f"{ANSWER} Thank you."),
        )
        h = pipeline_with(
            ScriptedHistory(sent), FakeClassifier(default=signals("faq")), client=client
        )
        record = h.pipeline.process(message("And on Sunday?"))
        assert (record.history_turns, record.history_answers) == (1, 1)

    def test_a_client_that_reads_no_history_never_calls_the_reader(self) -> None:
        reader = ScriptedHistory(TURNS)
        h = pipeline_with(reader, FakeClassifier(default=signals("faq")), client=config("auto"))
        record = h.pipeline.process(message(ASKED))
        assert record.decision == "answered"
        assert reader.asked == []
        assert record.history_turns == 0

    def test_a_client_that_sets_history_needs_a_reader(self) -> None:
        with pytest.raises(ConfigError, match="history reader"):
            pipeline_with(None, FakeClassifier(default=signals("faq")))

    def test_the_audit_record_says_how_much_was_read_for_the_console(self) -> None:
        h = pipeline_with(ScriptedHistory(TURNS), FakeClassifier(default=signals("faq")))
        record = h.pipeline.process(message("And on Sunday?"))
        assert (record.history_turns, record.history_answers) == (2, 1)
        assert record.to_dict()["follow_up"] == []
        assert (record.bot_replies, record.reply_cap) == (0, 5)

    def test_the_reader_is_not_asked_for_the_identity_answer_or_a_dropped_message(self) -> None:
        reader = ScriptedHistory(TURNS)
        h = pipeline_with(reader, FakeClassifier(default=signals("faq")))
        h.pipeline.process(message("Are you a bot?", message_id="a"))
        h.pipeline.process(message("   ", message_id="b"))
        assert reader.asked == []


class TestAnAnswerThatDidNotLand:
    """One answer, then the customer says so, asks again, or asks for a person."""

    def run(self, follow_up: TriageSignals, text: str) -> tuple[Harness, Any, Any]:
        classifier = FakeClassifier(by_message={"second": follow_up}, default=signals("faq"))
        reader = ScriptedHistory(())
        h = pipeline_with(reader, classifier)
        first = h.pipeline.process(message(ASKED, message_id="first"))
        reader.turns = (CUSTOMER, ASSISTANT)
        second = h.pipeline.process(message(text, message_id="second"))
        return h, first, second

    def test_the_customer_says_it_did_not_help(self) -> None:
        h, first, second = self.run(flagged(says_unhelpful=True), "That did not help at all.")
        assert first.decision == "answered"
        assert second.decision == "handed_off"
        assert second.tier == "needs_admin"
        assert second.reason == "the sender says the earlier answer did not help"
        assert second.follow_up == ("says_unhelpful",)
        assert [r.kind for r in h.sink.sent] == ["grounded_answer", "holding"]
        assert h.sink.sent[1].text == HOLDING

    def test_the_customer_rephrases_the_same_question(self) -> None:
        _, _, second = self.run(flagged(repeats_question=True), "I mean, when do you open?")
        assert second.decision == "handed_off"
        assert second.follow_up == ("repeats_question",)

    def test_the_customer_asks_for_a_person(self) -> None:
        _, _, second = self.run(
            dataclasses.replace(signals("faq"), asks_for_human=True), "Can I talk to someone?"
        )
        assert second.decision == "handed_off"
        assert second.reason == "the sender asked for a person"

    def test_a_new_question_after_an_answer_is_answered(self) -> None:
        h, _, second = self.run(signals("faq"), "Where is the workshop?")
        assert second.decision == "answered"
        assert second.follow_up == ()
        assert second.bot_replies == 1
        assert len(h.sink.sent) == 2

    def test_the_conversation_is_paused_for_a_person_afterwards(self) -> None:
        h, _, _ = self.run(flagged(says_unhelpful=True), "That did not help.")
        assert h.pipeline.is_paused("web", "conv-1")
        third = h.pipeline.process(message("Hello??", message_id="third"))
        assert third.decision == "left_for_person"

    def test_money_in_the_follow_up_goes_to_a_senior_person_not_the_admin(self) -> None:
        _, _, second = self.run(
            dataclasses.replace(signals("faq", money=True), says_unhelpful=True),
            "That did not help, I want my money back.",
        )
        assert second.tier == "needs_executive"


class TestTheBackstopCap:
    def test_the_reply_after_the_cap_goes_to_a_person_and_the_record_says_where_it_stood(
        self,
    ) -> None:
        client = reading(max_bot_replies_per_conversation=2)
        h = pipeline_with(
            ScriptedHistory(TURNS), FakeClassifier(default=signals("faq")), client=client
        )
        records = [
            h.pipeline.process(message(f"Question {n}?", message_id=f"m{n}")) for n in range(3)
        ]
        assert [r.decision for r in records] == ["answered", "answered", "handed_off"]
        assert records[2].reason == "bot reply cap reached (2 per conversation)"
        assert [(r.bot_replies, r.reply_cap) for r in records] == [(0, 2), (1, 2), (2, 2)]


class TestWhenTheConversationCannotBeRead:
    @pytest.mark.parametrize(
        "failure",
        [HistoryUnavailable("could not list messages"), RuntimeError("boom"), TimeoutError()],
    )
    def test_the_message_goes_to_a_person_not_to_a_guess(self, failure: BaseException) -> None:
        classifier = FakeClassifier(default=signals("faq"))
        h = pipeline_with(ScriptedHistory(fail=failure), classifier)
        record = h.pipeline.process(message("And on Sunday?"))
        assert record.decision == "handed_off"
        assert record.reason == "the conversation so far could not be read"
        assert HISTORY_UNAVAILABLE in record.tags
        assert classifier.calls == 0
        assert [r.kind for r in h.sink.sent] == ["holding"]

    def test_an_error_that_echoes_the_conversation_reaches_no_log_or_record(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        echo = RuntimeError(f"cannot read: {ASKED} / {ANSWER}")
        h = pipeline_with(ScriptedHistory(fail=echo), FakeClassifier(default=signals("faq")))
        with attached_caplog(caplog):
            record = h.pipeline.process(message("And on Sunday?"))
        assert ASKED not in caplog.text
        assert ANSWER not in caplog.text
        assert ASKED not in json.dumps(record.to_dict())
        assert ANSWER not in json.dumps(record.to_dict())


class TestTheConversationSoFarLeavesNoTrace:
    SECRET = (
        HistoryTurn("customer", "My name is Teodora Quill and my number is 555 0100."),
        HistoryTurn("assistant", ANSWER),
    )

    def test_no_log_or_audit_record_holds_an_earlier_message(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        h = pipeline_with(ScriptedHistory(self.SECRET), FakeClassifier(default=signals("faq")))
        with attached_caplog(caplog):
            record = h.pipeline.process(message("And on Sunday?"))
        dumped = json.dumps(record.to_dict()) + caplog.text + repr(record)
        assert "Teodora" not in dumped
        assert "555 0100" not in dumped

    def test_the_store_keeps_only_the_messages_it_was_given_not_the_history(self) -> None:
        h = pipeline_with(ScriptedHistory(self.SECRET), FakeClassifier(default=signals("faq")))
        h.pipeline.process(message("And on Sunday?"))
        stored = [h.store.read_content(row.id) for row in h.store.messages_in(1)]
        flattened = json.dumps([c for c in stored if c])
        assert "Teodora" not in flattened
        assert "555 0100" not in flattened

    def test_a_message_prints_without_its_history(self) -> None:
        shown = repr(dataclasses.replace(message("And on Sunday?"), history=self.SECRET))
        assert "Teodora" not in shown
        assert ANSWER not in shown


class TestTheAnswerIsWrittenFromTheKnowledgeNotFromEarlierReplies:
    class Recording:
        name = "recording"

        def __init__(self) -> None:
            self.requests: list[GenerationRequest] = []

        def generate(self, request: GenerationRequest) -> str:
            self.requests.append(request)
            return "We are closed on Sundays."

    entries = (
        KnowledgeEntry("KB-01", "Opening hours", "We are closed on Sundays.", ("sunday", "open")),
        KnowledgeEntry("KB-02", "Joining", "Bring a proof of address.", ("join", "member")),
    )

    def answer(self, message_: IncomingMessage) -> tuple[HandlerResult, list[GenerationRequest]]:
        generator = self.Recording()
        handler = GroundedAnswer(InMemoryRetriever(self.entries), generator, min_score=0.3)
        result = handler.handle(
            HandlerRequest(
                message_, decide(signals("faq"), bike_config().triage), with_history(turns=4)
            )
        )
        return result, generator.requests

    def test_the_generator_is_given_the_history_and_the_rule_that_it_is_not_a_source(self) -> None:
        asked = dataclasses.replace(message("And on Sunday?"), history=TURNS)
        result, requests = self.answer(asked)
        assert result.outcome == "reply"
        assert requests[0].history == TURNS
        assert EARLIER_MESSAGES_RULE in requests[0].instructions
        assert [source.id for source in result.sources] == ["KB-01"]

    def test_without_history_the_instructions_are_exactly_what_they_were(self) -> None:
        _, requests = self.answer(message("Are you open on Sunday?"))
        assert requests[0].history == ()
        assert EARLIER_MESSAGES_RULE not in requests[0].instructions

    def test_a_follow_up_that_names_nothing_is_searched_with_the_question_it_follows(self) -> None:
        asked = dataclasses.replace(
            message("And what is needed for it?"),
            history=(HistoryTurn("customer", "How do I join as a member?"), ASSISTANT),
        )
        result, _ = self.answer(asked)
        assert [source.id for source in result.sources] == ["KB-02"]

    def test_the_same_follow_up_with_no_history_goes_to_a_person(self) -> None:
        result, _ = self.answer(message("And what is needed for it?"))
        assert result.outcome == "hand_off"

    def test_an_extractive_answer_is_unchanged_by_history(self) -> None:
        handler = GroundedAnswer(
            InMemoryRetriever(self.entries), ExtractiveGenerator(), min_score=0.3
        )
        request = HandlerRequest(
            dataclasses.replace(message("Are you open on Sunday?"), history=TURNS),
            decide(signals("faq"), bike_config().triage),
            with_history(turns=4),
        )
        assert handler.handle(request).text == "We are closed on Sundays."


def test_the_pipeline_default_registry_still_answers_without_history() -> None:
    h = harness(handlers=registry())
    assert h.pipeline.process(message(ASKED)).decision == "answered"
