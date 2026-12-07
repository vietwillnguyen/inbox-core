"""Whole-knowledge answering: every entry is the context, and the reply cites what it used.

``knowledge.answering = "whole"`` is for a knowledge base small enough to send
with every message. A short, casual question that shares no word with the entry
that answers it ("when do you guys teach?") is answered, the reply's sources
are the entries the generator says it used, and the price and payment checks
hold the reply to those alone.
"""

from __future__ import annotations

import dataclasses
import secrets
from typing import Any

import pytest

from inbox_core.chatwoot.app import default_handlers
from inbox_core.config import (
    DEFAULT_WHOLE_MAX_TOKENS,
    ClientConfig,
    ConfigError,
    DeliveryPolicy,
    KnowledgePolicy,
)
from inbox_core.crypto import FieldCipher
from inbox_core.delivery import DeliveryMode
from inbox_core.handlers import (
    ExtractiveGenerator,
    GenerationRequest,
    GroundedAnswer,
    HandlerRegistry,
    HandlerRequest,
    HandlerResult,
    take_citations,
)
from inbox_core.knowledge import (
    InMemoryRetriever,
    KnowledgeEntry,
    Passage,
    WholeKnowledge,
    estimate_tokens,
)
from inbox_core.pipeline import UNSTATED_PAYMENT, UNSTATED_PRICE, InMemoryAuditSink, Pipeline
from inbox_core.prompts import CITATION_MARKER, render_answer_instructions
from inbox_core.store.memory import InMemoryConversationStore
from inbox_core.testing.fakes import FakeClassifier, RecordingNotifier, RecordingSink, signals
from inbox_core.triage import TriageDecision
from tests.helpers import bike_config, message
from tests.knowledge.test_config import parse, problems

ENTRIES = (
    KnowledgeEntry(
        "class-times",
        "Class schedule",
        "Lessons run Tuesday and Thursday evenings, 6pm to 8pm, at the community hall.",
        keywords=("class times", "schedule"),
    ),
    KnowledgeEntry(
        "how-to-volunteer",
        "How do I sign up to volunteer?",
        "Fill in the volunteer form, then pick the sessions you can make.",
        keywords=("volunteer", "sign up"),
    ),
    KnowledgeEntry(
        "prices",
        "Workshop prices",
        "A basic service costs £45. Bank transfer to account 0071 0012 34567.",
    ),
)
QUESTION = "when do you guys teach?"


def whole_config(**knowledge: Any) -> ClientConfig:
    return dataclasses.replace(
        bike_config(), knowledge=KnowledgePolicy(answering="whole", **knowledge)
    )


class Says:
    """A generator that says what it was told and keeps what it was given."""

    name = "says"

    def __init__(self, text: str) -> None:
        self.text = text
        self.seen: list[GenerationRequest] = []

    def generate(self, request: GenerationRequest) -> str:
        self.seen.append(request)
        return self.text


def ask(text: str, *, question: str = QUESTION, config: ClientConfig | None = None) -> Any:
    config = config or whole_config()
    generator = Says(text)
    handler = GroundedAnswer.whole_knowledge(config, ENTRIES, generator)
    decision = TriageDecision("faq", "en", 0.9, False, False, "test", tier="auto_answer")
    result = handler.handle(HandlerRequest(message(question), decision, config))
    return result, generator


class TestTheSetting:
    def test_retrieval_is_the_default(self) -> None:
        policy = KnowledgePolicy()
        assert policy.answering == "retrieval"
        assert policy.whole_max_tokens == DEFAULT_WHOLE_MAX_TOKENS

    def test_it_is_read_from_the_configuration(self) -> None:
        knowledge = parse('[knowledge]\nanswering = "whole"\nwhole_max_tokens = 9000').knowledge
        assert (knowledge.answering, knowledge.whole_max_tokens) == ("whole", 9000)

    def test_an_unknown_way_of_answering_is_refused(self) -> None:
        assert "knowledge.answering must be one of retrieval, whole" in problems(
            '[knowledge]\nanswering = "everything"'
        )

    @pytest.mark.parametrize("written", ["0", "-5", "1.5", "true", "'20000'"])
    def test_a_limit_that_is_not_a_positive_whole_number_is_refused(self, written: str) -> None:
        assert "knowledge.whole_max_tokens must be a whole number of at least 1" in problems(
            f"[knowledge]\nwhole_max_tokens = {written}"
        )

    def test_the_size_is_checked_only_when_answering_from_the_whole_knowledge(self) -> None:
        KnowledgePolicy(whole_max_tokens=10).check_whole_knowledge(10_000)
        KnowledgePolicy(answering="whole", whole_max_tokens=10).check_whole_knowledge(10)
        with pytest.raises(ConfigError, match=r"about 11 tokens, over knowledge\.whole_max_tokens"):
            KnowledgePolicy(answering="whole", whole_max_tokens=10).check_whole_knowledge(11)


class TestTheSizeEstimate:
    def test_it_is_four_bytes_of_utf8_a_token_rounded_up(self) -> None:
        assert estimate_tokens("") == 0
        assert estimate_tokens("abcd") == 1
        assert estimate_tokens("abcde") == 2
        # "ọ" is three bytes: Vietnamese counts for more than its letters.
        assert estimate_tokens("học") == 2

    def test_the_whole_knowledge_is_measured_as_the_generator_is_given_it(self) -> None:
        context = "\n\n".join(f"[{e.id}] {e.title}\n{e.text}" for e in ENTRIES)
        assert WholeKnowledge(ENTRIES).tokens == estimate_tokens(context)


class TestTheContext:
    def test_every_entry_is_given_whatever_the_question(self) -> None:
        # The question shares no word with the entry that answers it.
        assert not any(
            p.entry.id == "class-times"
            for p in InMemoryRetriever(ENTRIES).search(QUESTION, limit=3)
        )
        result, generator = ask(f"Tuesday and Thursday evenings.\n{CITATION_MARKER} [class-times]")
        assert result.outcome == "reply", result.reason
        assert [p.entry.id for p in generator.seen[0].passages] == [e.id for e in ENTRIES]

    def test_the_generator_is_asked_to_cite(self) -> None:
        _, generator = ask(f"Tuesday.\n{CITATION_MARKER} [class-times]")
        request = generator.seen[0]
        assert request.cite_sources
        assert CITATION_MARKER in request.instructions
        # Every other rule is the same as when answering from retrieved passages.
        retrieval = render_answer_instructions(whole_config(), "en")
        assert request.instructions.startswith(retrieval)

    def test_retrieval_does_not_ask_for_citations(self) -> None:
        assert CITATION_MARKER not in render_answer_instructions(bike_config(), "en")

    def test_a_knowledge_base_over_the_limit_is_refused(self) -> None:
        with pytest.raises(ConfigError, match=r"knowledge\.whole_max_tokens \(10\)"):
            GroundedAnswer.whole_knowledge(whole_config(whole_max_tokens=10), ENTRIES, Says(""))

    def test_duplicate_ids_are_refused(self) -> None:
        with pytest.raises(ValueError, match="duplicate knowledge entry id"):
            WholeKnowledge((ENTRIES[0], ENTRIES[0]))

    def test_no_knowledge_is_refused(self) -> None:
        with pytest.raises(ConfigError, match="has no entries"):
            GroundedAnswer.whole_knowledge(whole_config(), (), Says(""))


class TestCitations:
    def test_the_sources_are_the_entries_cited_and_the_reply_never_names_them(self) -> None:
        result, _ = ask(
            "Lessons are Tuesday and Thursday evenings.\n"
            f"{CITATION_MARKER} [class-times] [how-to-volunteer]"
        )
        assert result.outcome == "reply"
        assert result.text == "Lessons are Tuesday and Thursday evenings."
        assert [s.id for s in result.sources] == ["class-times", "how-to-volunteer"]
        assert result.sources[0].passage.startswith("Class schedule\n")

    def test_an_id_written_in_the_reply_is_taken_out_and_counted(self) -> None:
        result, _ = ask("Lessons are Tuesday evenings [class-times]. See you!")
        assert result.outcome == "reply"
        assert result.text == "Lessons are Tuesday evenings. See you!"
        assert [s.id for s in result.sources] == ["class-times"]

    def test_an_id_that_names_no_entry_is_ignored(self) -> None:
        result, _ = ask(f"Tuesday.\n{CITATION_MARKER} [made-up], [class-times]")
        assert [s.id for s in result.sources] == ["class-times"]

    def test_a_reply_that_cites_nothing_is_handed_off(self) -> None:
        for text in ("Lessons are Tuesday evenings.", f"Tuesday.\n{CITATION_MARKER} [made-up]"):
            result, _ = ask(text)
            assert (result.outcome, result.reason) == (
                "hand_off",
                "the answer cited no knowledge entry",
            )

    def test_a_refusal_is_still_a_refusal(self) -> None:
        result, _ = ask(f"INSUFFICIENT_CONTEXT\n{CITATION_MARKER} [class-times]")
        assert result.reason == "the generator found the context insufficient"

    @pytest.mark.parametrize(
        "text",
        [
            "Tuesday.\nSOURCES: [class-times]",
            "Tuesday.\nSources: class-times, how-to-volunteer",
            "Tuesday.\n**SOURCES:** [class-times]",
            "Tuesday. SOURCES: [class-times]",
            "Tuesday.\n\nSOURCES: `class-times`",
        ],
    )
    def test_the_citation_line_is_read_in_the_shapes_models_write_it(self, text: str) -> None:
        passages = [Passage(entry, 1.0) for entry in ENTRIES]
        reply, cited = take_citations(text, passages)
        assert reply == "Tuesday."
        assert cited[0].entry.id == "class-times"

    def test_other_bracketed_text_is_left_alone(self) -> None:
        passages = [Passage(entry, 1.0) for entry in ENTRIES]
        reply, cited = take_citations(
            f"Bring [optional] snacks.\n{CITATION_MARKER} [prices]", passages
        )
        assert reply == "Bring [optional] snacks."
        assert [p.entry.id for p in cited] == ["prices"]

    def test_the_extractive_stand_in_cites_its_passage(self) -> None:
        config = whole_config()
        handler = GroundedAnswer.whole_knowledge(config, ENTRIES, ExtractiveGenerator())
        decision = TriageDecision("faq", "en", 0.9, False, False, "test", tier="auto_answer")
        result = handler.handle(HandlerRequest(message(QUESTION), decision, config))
        assert result.text == ENTRIES[0].text
        assert [s.id for s in result.sources] == ["class-times"]


class TestTheService:
    def test_the_default_is_unchanged(self) -> None:
        handler = default_handlers(bike_config(), InMemoryRetriever(ENTRIES), Says("x"))
        faq = handler.for_category("faq")
        assert isinstance(faq, GroundedAnswer)
        assert not isinstance(faq._retriever, WholeKnowledge)

    def test_it_answers_from_the_whole_knowledge_when_the_client_says_so(self) -> None:
        handler = default_handlers(whole_config(), InMemoryRetriever(ENTRIES), Says("x"))
        faq = handler.for_category("faq")
        assert isinstance(faq, GroundedAnswer)
        assert isinstance(faq._retriever, WholeKnowledge)

    def test_it_does_not_start_with_knowledge_over_the_limit(self) -> None:
        with pytest.raises(ConfigError, match="whole_max_tokens"):
            default_handlers(
                whole_config(whole_max_tokens=10), InMemoryRetriever(ENTRIES), Says("x")
            )


def run(text: str) -> tuple[Any, RecordingSink]:
    """One message through the pipeline, answered from the whole knowledge."""
    config = dataclasses.replace(
        whole_config(),
        delivery=DeliveryPolicy(
            mode=DeliveryMode.AUTO,
            auto_languages=frozenset({"en"}),
            holding={"en": "A person will reply here."},
        ),
    )
    handler = GroundedAnswer.whole_knowledge(config, ENTRIES, Says(text))
    sink = RecordingSink()
    pipeline = Pipeline(
        config=config,
        classifier=FakeClassifier(default=signals("faq")),
        handlers=HandlerRegistry({"faq": handler}),
        sink=sink,
        store=InMemoryConversationStore(cipher=FieldCipher({"k1": secrets.token_bytes(32)}, "k1")),
        notifier=RecordingNotifier(),
        audit=InMemoryAuditSink(),
        sleep=lambda _: None,
    )
    return pipeline.process(message("How much is a service?")), sink


class TestTheChecksHoldTheReplyToTheEntriesItCites:
    """Every entry is context, but only the cited ones may back a price or a payment detail."""

    def test_a_price_from_the_cited_entry_is_sent(self) -> None:
        record, sink = run(f"A basic service costs £45.\n{CITATION_MARKER} [prices]")
        assert record.decision == "answered", record.reason
        assert record.sources == ("prices",)
        assert sink.sent[0].text == "A basic service costs £45."

    def test_a_price_from_an_entry_it_does_not_cite_is_handed_off(self) -> None:
        record, _ = run(f"A basic service costs £45.\n{CITATION_MARKER} [class-times]")
        assert (record.tier, record.reason) == ("needs_executive", UNSTATED_PRICE)

    def test_an_account_number_from_an_entry_it_does_not_cite_is_handed_off(self) -> None:
        record, _ = run(f"Transfer to 0071 0012 34567.\n{CITATION_MARKER} [how-to-volunteer]")
        assert (record.tier, record.reason) == ("needs_executive", UNSTATED_PAYMENT)


def test_a_handler_result_never_carries_the_citation_line() -> None:
    result, _ = ask(f"Tuesday.\n{CITATION_MARKER} [class-times]")
    assert isinstance(result, HandlerResult)
    assert CITATION_MARKER not in result.text
    assert "class-times" not in result.text
