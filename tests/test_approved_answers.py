"""Approved answers kept as numbered versions in the service's database.

Intent: INC-134's plan, part learned-answers-store - a versions table like INC-104's settings
store, with restore and a Markdown export; a save from a stale base is refused; what each reply
cited is kept as ids and times so an answer nobody cites for 90 days can be listed.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine

from inbox_core.approved_answers import (
    AnswersConflict,
    AnswersRejected,
    ApprovedAnswer,
    SqlAlchemyApprovedAnswers,
    to_markdown,
)
from inbox_core.knowledge import parse_markdown_knowledge
from inbox_core.store.sqlalchemy import create_schema

START = datetime(2026, 5, 1, 9, 0, tzinfo=UTC)


class Moving:
    """A clock a test moves."""

    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Moving:
    return Moving()


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    built = create_engine(f"sqlite:///{tmp_path / 'service.db'}")
    create_schema(built)
    yield built
    built.dispose()


@pytest.fixture
def versions(engine: Engine, clock: Moving) -> SqlAlchemyApprovedAnswers:
    return SqlAlchemyApprovedAnswers(engine, clock=clock)


def answer(number: int, title: str, text: str, **changes: object) -> ApprovedAnswer:
    values: dict[str, object] = {
        "id": f"approved-{number}",
        "title": title,
        "keywords": ("pressure", "washer"),
        "text": text,
        "expires": None,
        "by": "chatwoot-user:5",
        "at": START,
        "suggestion": None,
    }
    values.update(changes)
    return ApprovedAnswer(**values)  # type: ignore[arg-type]


WASHER = answer(1, "Do you lend pressure washers?", "Yes, on Wednesdays at the front desk.")
LADDER = answer(2, "Do you lend long ladders?", "Ladders over three metres stay in the shop.")


def test_a_database_with_no_answer_has_no_version(versions: SqlAlchemyApprovedAnswers) -> None:
    assert versions.latest_number() == 0
    assert versions.current() is None
    assert versions.history() == ()


def test_each_save_is_the_next_version_with_what_it_changed(
    versions: SqlAlchemyApprovedAnswers,
) -> None:
    one = versions.save(
        [WASHER], base=0, next_id=2, author="Dana", note="approved suggestion 7", source="approve"
    )
    two = versions.save(
        [WASHER, LADDER], base=1, next_id=3, author="Sam", note="added by hand", source="manual"
    )
    three = versions.save(
        [LADDER], base=2, next_id=3, author="Sam", note="removed approved-1", source="manual"
    )

    assert [(v.number, v.changed) for v in (one, two, three)] == [
        (1, ("approved-1",)),
        (2, ("approved-2",)),
        (3, ("approved-1",)),
    ]
    assert [v.number for v in versions.history()] == [3, 2, 1]
    kept = versions.get(1)
    assert kept is not None
    assert kept.answers == (WASHER,)
    assert (kept.author, kept.note, kept.source, kept.next_id) == (
        "Dana",
        "approved suggestion 7",
        "approve",
        2,
    )


def test_a_save_from_a_stale_base_is_refused_and_changes_nothing(
    versions: SqlAlchemyApprovedAnswers,
) -> None:
    versions.save([WASHER], base=0, next_id=2, author="Dana", note="", source="approve")

    with pytest.raises(AnswersConflict) as conflict:
        versions.save([LADDER], base=0, next_id=2, author="Sam", note="", source="approve")

    assert (conflict.value.base, conflict.value.current) == (0, 1)
    assert versions.latest_number() == 1
    current = versions.current()
    assert current is not None
    assert current.answers == (WASHER,)


def test_a_set_that_cannot_be_a_version_is_refused(versions: SqlAlchemyApprovedAnswers) -> None:
    with pytest.raises(AnswersRejected, match="share an id"):
        versions.save([WASHER, WASHER], base=0, next_id=2, author="Dana", note="", source="approve")
    with pytest.raises(AnswersRejected, match="note"):
        versions.save([WASHER], base=0, next_id=2, author="Dana", note="x" * 401, source="approve")
    with pytest.raises(AnswersRejected, match="no version 4"):
        versions.save([WASHER], base=4, next_id=2, author="Dana", note="", source="approve")
    assert versions.latest_number() == 0


def test_an_answers_expiry_and_origin_survive_the_table(
    versions: SqlAlchemyApprovedAnswers,
) -> None:
    dated = answer(1, "Is the sale on?", "The sale runs until Friday.", expires=date(2026, 5, 8))
    from_suggestion = answer(2, "Is the roof open?", "Yes, on dry days.", suggestion=14)

    versions.save([dated, from_suggestion], base=0, next_id=3, author="A", note="", source="manual")

    found = versions.current()
    assert found is not None
    assert found.answers == (dated, from_suggestion)
    assert found.answers[0].entry().expires == date(2026, 5, 8)


def test_the_markdown_export_reads_back_as_the_same_answers() -> None:
    dated = answer(2, "Is the sale on?", "The sale runs until Friday.", expires=date(2026, 5, 8))

    text = to_markdown([WASHER, dated])

    assert [e.id for e in parse_markdown_knowledge(text)] == ["approved-1", "approved-2"]
    read = parse_markdown_knowledge(text)
    assert read[0].title == "Do you lend pressure washers?"
    assert read[0].keywords == ("pressure", "washer")
    assert read[1].expires == date(2026, 5, 8)
    assert "Generated by" not in text


def test_uses_say_when_each_answer_was_last_cited_and_how_many_in_a_week(
    versions: SqlAlchemyApprovedAnswers, clock: Moving
) -> None:
    versions.record_uses(["approved-1", "approved-1", "approved-2"], kind="cited")
    clock.now = START + timedelta(days=3)
    versions.record_uses(["approved-1"], kind="cited")
    versions.record_uses(["approved-2"], kind="kept")

    assert versions.last_citations() == {
        "approved-1": START + timedelta(days=3),
        "approved-2": START,
    }
    assert versions.last_uses()["approved-2"] == START + timedelta(days=3)
    assert versions.citations_since(START + timedelta(days=1)) == 1
    assert versions.citations_since(START) == 2


def test_removed_answers_and_old_uses_are_forgotten(versions: SqlAlchemyApprovedAnswers) -> None:
    versions.record_uses(["approved-1", "approved-2"], kind="cited")

    versions.forget_uses(["approved-1"])
    assert set(versions.last_uses()) == {"approved-2"}
    assert versions.prune_uses(START + timedelta(days=1)) == 1
    assert versions.last_uses() == {}
