"""The knowledge in three layers, the middle one live.

Intent: INC-134's plan, part learned-answers-store - the retriever reads the hand-written
answers, then approved answers, then synced entries; every worker reloads; a message in flight
keeps its knowledge.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine

from inbox_core.approved_answers import ApprovedAnswer, SqlAlchemyApprovedAnswers
from inbox_core.config import KnowledgeSource
from inbox_core.knowledge import KnowledgeEntry
from inbox_core.knowledge.live import LiveKnowledge, layered, split_layers
from inbox_core.knowledge.sync import render
from inbox_core.store.sqlalchemy import create_schema

HAND = KnowledgeEntry("H-1", "Opening hours", "Open Wednesday and Saturday, ten to four.")
SYNCED = KnowledgeEntry(
    "S-1", "Pressure washer loans", "Pressure washers are lent on Wednesdays only."
)
APPROVED = ApprovedAnswer(
    "approved-1",
    "Pressure washer loans",
    ("pressure", "washer"),
    "Pressure washers are lent on Wednesdays only.",
    None,
    "chatwoot-user:5",
    datetime(2026, 5, 1, tzinfo=UTC),
)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    built = create_engine(f"sqlite:///{tmp_path / 'service.db'}")
    create_schema(built)
    yield built
    built.dispose()


def save(versions: SqlAlchemyApprovedAnswers, *answers: ApprovedAnswer) -> None:
    current = versions.latest_number()
    versions.save(list(answers), base=current, next_id=9, author="Dana", note="", source="manual")


def test_the_layers_are_ordered_hand_written_then_approved_then_synced() -> None:
    other = KnowledgeEntry("approved-2", "Ladders", "Ladders stay in the shop.")

    entries = layered([HAND], [APPROVED.entry(), other], [SYNCED])

    assert [e.id for e in entries] == ["H-1", "approved-1", "approved-2", "S-1"]


def test_an_approved_entry_whose_id_a_file_uses_is_left_out_not_fatal() -> None:
    clash = KnowledgeEntry("S-1", "Pressure washers", "An approved answer with a used id.")

    assert [e.id for e in layered([HAND], [clash], [SYNCED])] == ["H-1", "S-1"]


def test_an_approved_answer_ranks_before_a_synced_entry_of_the_same_words(
    engine: Engine,
) -> None:
    versions = SqlAlchemyApprovedAnswers(engine)
    save(versions, APPROVED)
    knowledge = LiveKnowledge([HAND], [SYNCED], answers=versions)

    found = knowledge.search("Pressure washer loans", limit=2)

    assert [p.entry.id for p in found] == ["approved-1", "S-1"]


def test_a_second_worker_runs_a_new_version_on_its_next_catch_up(engine: Engine) -> None:
    versions = SqlAlchemyApprovedAnswers(engine)
    first = LiveKnowledge([HAND], [SYNCED], answers=versions)
    second = LiveKnowledge([HAND], [SYNCED], answers=SqlAlchemyApprovedAnswers(engine))
    assert [e.id for e in second.entries] == ["H-1", "S-1"]

    save(versions, APPROVED)
    first.catch_up()
    second.catch_up()

    assert [e.id for e in first.entries] == ["H-1", "approved-1", "S-1"]
    assert [e.id for e in second.entries] == ["H-1", "approved-1", "S-1"]
    assert (first.number, second.number) == (1, 1)


def test_a_message_in_flight_keeps_the_knowledge_it_began_with(engine: Engine) -> None:
    versions = SqlAlchemyApprovedAnswers(engine)
    knowledge = LiveKnowledge([HAND], [SYNCED], answers=versions)
    in_flight = knowledge.pinned()

    save(versions, APPROVED)
    knowledge.catch_up()

    assert [p.entry.id for p in in_flight.search("Pressure washer loans", limit=3)] == ["S-1"]
    assert [p.entry.id for p in knowledge.pinned().search("Pressure washer loans", limit=3)] == [
        "approved-1",
        "S-1",
    ]


def test_a_version_that_cannot_be_read_changes_nothing(engine: Engine) -> None:
    versions = SqlAlchemyApprovedAnswers(engine)
    knowledge = LiveKnowledge([HAND], [SYNCED], answers=versions)
    engine.dispose()
    broken = LiveKnowledge(
        [HAND],
        [SYNCED],
        answers=SqlAlchemyApprovedAnswers(
            create_engine("sqlite:///" + str(Path("/nonexistent-dir") / "x.db"))
        ),
    )

    broken.catch_up()

    assert [e.id for e in broken.entries] == ["H-1", "S-1"]
    assert knowledge.number == 0


def test_a_hand_written_file_is_wholly_hand_written(tmp_path: Path) -> None:
    file = tmp_path / "answers.md"
    file.write_text("## H-1 Opening hours\nOpen Wednesday and Saturday.\n", encoding="utf-8")

    hand, synced = split_layers([HAND], knowledge_file=file, sources=(), config_dir=tmp_path)

    assert (hand, synced) == ((HAND,), ())


def test_a_synced_file_is_split_by_the_clients_markdown_sources(tmp_path: Path) -> None:
    (tmp_path / "knowledge").mkdir()
    (tmp_path / "knowledge" / "answers.md").write_text(
        "## H-1 Opening hours\nOpen Wednesday and Saturday, ten to four.\n", encoding="utf-8"
    )
    synced_file = tmp_path / "knowledge.md"
    synced_file.write_text(render([HAND, SYNCED]), encoding="utf-8")
    sources = (KnowledgeSource(id="written", type="markdown", path="knowledge/answers.md"),)

    hand, synced = split_layers(
        [HAND, SYNCED], knowledge_file=synced_file, sources=sources, config_dir=tmp_path
    )

    assert (hand, synced) == ((HAND,), (SYNCED,))


def test_whole_knowledge_answers_follow_an_approval_with_no_rebuild(engine: Engine) -> None:
    from dataclasses import replace

    from inbox_core.config import KnowledgePolicy
    from inbox_core.handlers import GenerationRequest, GroundedAnswer, HandlerRequest
    from inbox_core.triage import TriageDecision
    from tests.helpers import bike_config, message

    seen: list[list[str]] = []

    class Generator:
        name = "recording"

        def generate(self, request: GenerationRequest) -> str:
            seen.append([p.entry.id for p in request.passages])
            return "Washers are lent on Wednesdays.\nSOURCES: [approved-1]"

    config = replace(bike_config(), knowledge=KnowledgePolicy(answering="whole"))
    versions = SqlAlchemyApprovedAnswers(engine)
    knowledge = LiveKnowledge([HAND], [SYNCED], answers=versions)
    handler = GroundedAnswer.whole_knowledge(
        config, knowledge.entries, Generator(), live=knowledge.whole()
    )
    decision = TriageDecision("faq", "en", 0.9, False, False, "test", tier="auto_answer")

    handler.handle(HandlerRequest(message("Do you lend pressure washers?"), decision, config))
    save(versions, APPROVED)
    knowledge.catch_up()
    result = handler.handle(
        HandlerRequest(message("Do you lend pressure washers?"), decision, config)
    )

    assert seen == [["H-1", "S-1"], ["H-1", "approved-1", "S-1"]]
    assert [s.id for s in result.sources] == ["approved-1"]
