"""The starter client: a new client sets up no topic and the assistant answers by default.

Intent: the answer-by-default plan. The starter holds one catch-all topic the assistant
answers; the rules that send a message to a person are in code. The assistant still sends only
an answer that cites a passage of the knowledge and clears the confidence check.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

from inbox_core.config import ClientConfig, load_config
from inbox_core.delivery import DeliveryMode
from inbox_core.evals.golden import load_golden_set
from inbox_core.handlers import ExtractiveGenerator, GroundedAnswer, HandlerRegistry
from inbox_core.knowledge import InMemoryRetriever, load_markdown_knowledge
from inbox_core.pipeline import AuditRecord, InMemoryAuditSink, Pipeline
from inbox_core.store.memory import InMemoryConversationStore
from inbox_core.testing.fakes import FakeClassifier, RecordingNotifier, RecordingSink, signals
from tests.helpers import message

STARTER = Path(__file__).parents[1] / "src" / "inbox_core" / "examples" / "starter"


def starter_config() -> ClientConfig:
    return load_config(STARTER / "client.toml")


def ask(text: str, *, confidence: float = 0.9, **flags: bool) -> tuple[AuditRecord, RecordingSink]:
    base = starter_config()
    config = dataclasses.replace(
        base, delivery=dataclasses.replace(base.delivery, mode=DeliveryMode.AUTO)
    )
    sink = RecordingSink()
    pipeline = Pipeline(
        config=config,
        classifier=FakeClassifier(
            default=dataclasses.replace(
                signals("general", confidence=confidence),
                **flags,  # type: ignore[arg-type]
            )
        ),
        handlers=HandlerRegistry(
            {
                "general": GroundedAnswer(
                    InMemoryRetriever(load_markdown_knowledge(STARTER / "knowledge.md")),
                    ExtractiveGenerator(),
                    min_score=0.5,
                )
            }
        ),
        sink=sink,
        store=InMemoryConversationStore(),
        notifier=RecordingNotifier(),
        audit=InMemoryAuditSink(),
    )
    return pipeline.process(message(text)), sink


def test_a_new_client_sets_up_no_topic_beyond_the_catch_all() -> None:
    config = starter_config()
    assert [rule.name for rule in config.triage.categories] == ["general", "automated"]
    assert config.triage.fallback_category == "general"
    assert config.triage.auto_answer_categories == frozenset({"general"})
    assert config.triage.person_languages == ()
    assert config.delivery.mode is DeliveryMode.OFF


def test_the_starters_golden_set_fits_its_settings() -> None:
    cases = load_golden_set(STARTER / "golden.toml", starter_config())
    assert {case.expected_tier for case in cases} == {
        "auto_answer",
        "needs_admin",
        "needs_executive",
        "skip",
    }


def test_the_assistant_answers_what_the_knowledge_covers_with_no_topic_set_up() -> None:
    record, sink = ask("When is the workshop open on Saturday?")
    assert (record.decision, record.delivery) == ("answered", "sent")
    assert record.sources == ("HR-01",)
    assert sink.held == []


def test_a_question_the_knowledge_cannot_answer_goes_to_a_person() -> None:
    record, sink = ask("Do you sell second-hand ladders?")
    assert record.decision == "handed_off"
    assert [reply.kind for reply in sink.sent] == ["holding"]


def test_an_unsure_assistant_goes_to_a_person_even_with_an_answer_in_the_knowledge() -> None:
    record, sink = ask("When is the workshop open on Saturday?", confidence=0.3)
    assert (record.decision, record.tier) == ("handed_off", "needs_admin")
    assert [reply.kind for reply in sink.sent] == ["holding"]


def test_asking_for_a_person_goes_to_a_person() -> None:
    record, _ = ask("When is the workshop open? Put me through to a person.", asks_for_human=True)
    assert (record.decision, record.tier) == ("handed_off", "needs_admin")


def test_a_mention_of_money_goes_to_a_senior_person() -> None:
    record, _ = ask(
        "When is the workshop open? I want a refund.", mentions_money_or_commitment=True
    )
    assert (record.decision, record.tier) == ("handed_off", "needs_executive")
