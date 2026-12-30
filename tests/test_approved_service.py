"""What an administrator does with approved answers, and the checks before every save.

Intent: INC-134's plan, part learned-answers-store - before saving, run the knowledge gate, the
whole-knowledge size limit and the known questions; refuse an approved title equal to a
hand-written one; support an expiry; list answers no reply cited in 90 days to keep or remove;
administrators may add, edit and remove answers by hand; restore an earlier version.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine

from inbox_core.approved_answers import (
    AnswersConflict,
    AnswersVersion,
    ApprovedAnswer,
    SqlAlchemyApprovedAnswers,
)
from inbox_core.approved_service import (
    AnswerNotFoundError,
    AnswerRefusedError,
    ApprovedAnswers,
)
from inbox_core.config import ClientConfig, KnowledgePolicy, SmokeCheck
from inbox_core.knowledge import KnowledgeEntry
from inbox_core.knowledge.live import LiveKnowledge
from inbox_core.store.sqlalchemy import create_schema
from inbox_core.suggestions import SuggestionView
from tests.helpers import bike_config

START = datetime(2026, 5, 1, 9, 0, tzinfo=UTC)
HAND = KnowledgeEntry("H-1", "Opening hours", "Open Wednesday and Saturday, ten to four.")
SYNCED = KnowledgeEntry("S-1", "Ladder loans", "Ladders are lent on request at the desk.")
ANSWER = "Yes, pressure washers are lent at the front desk."


class Moving:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


class Rig:
    """The manager over a real database, a live knowledge and a settable known-question check."""

    def __init__(self, tmp_path: Path, config: ClientConfig) -> None:
        self.engine: Engine = create_engine(f"sqlite:///{tmp_path / 'service.db'}")
        create_schema(self.engine)
        self.clock = Moving()
        self.config = config
        self.versions = SqlAlchemyApprovedAnswers(self.engine, clock=self.clock)
        self.knowledge = LiveKnowledge([HAND], [SYNCED], answers=self.versions)
        self.failing: set[str] = set()
        self.failing_before = False
        self.asked: list[int] = []
        self.manager = ApprovedAnswers(
            self.versions,
            self.knowledge,
            config=lambda: self.config,
            known_questions=self.known,
            clock=self.clock,
        )

    def known(
        self,
        config: ClientConfig,
        approved: Sequence[KnowledgeEntry],
        replaced: Mapping[str, str],
    ) -> list[str]:
        self.asked.append(len(approved))
        return sorted(self.failing) if approved or self.failing_before else []

    def add(
        self, title: str = "Do you lend pressure washers?", text: str = ANSWER
    ) -> ApprovedAnswer:
        return self.manager.add(
            title=title, keywords=["pressure", "washer"], text=text, expires=None, by="Dana"
        )


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    built = Rig(tmp_path, bike_config())
    yield built
    built.engine.dispose()


def suggestion(number: int = 7, **changes: object) -> SuggestionView:
    values: dict[str, object] = {
        "id": number,
        "conversation_id": 1,
        "trigger": "handoff_gap",
        "reason_code": "low_score",
        "status": "waiting",
        "asked_count": 1,
        "created_at": START,
        "last_reply_at": START,
        "written_at": START,
        "decided_at": None,
        "decided_by": None,
        "skip_rule": None,
        "joined_to": None,
        "similar_entry": None,
        "fact_change": None,
        "reject_reason": None,
        "language": "en",
        "expires_on": None,
        "title": "Do you lend pressure washers?",
        "keywords": ("pressure", "washer"),
        "answer": ANSWER,
    }
    values.update(changes)
    return SuggestionView(**values)  # type: ignore[arg-type]


def test_approving_a_suggestion_saves_it_and_runs_it_here_at_once(rig: Rig) -> None:
    rig.manager.add_answer(suggestion(), by="Dana")

    [kept] = rig.manager.answers()
    assert (kept.id, kept.suggestion, kept.by, kept.text) == ("approved-1", 7, "Dana", ANSWER)
    assert [e.id for e in rig.knowledge.entries] == ["H-1", "approved-1", "S-1"]


def test_approving_the_same_suggestion_again_adds_nothing(rig: Rig) -> None:
    rig.manager.add_answer(suggestion(), by="Dana")
    rig.manager.add_answer(suggestion(), by="Dana")

    assert len(rig.manager.answers()) == 1
    assert rig.versions.latest_number() == 1


def test_a_title_equal_to_a_hand_written_one_is_refused_ignoring_case_and_accents(
    rig: Rig,
) -> None:
    with pytest.raises(AnswerRefusedError) as refused:
        rig.manager.add_answer(suggestion(title="OPENING  hours"), by="Dana")

    assert refused.value.rule == "hand_written_title"
    assert rig.versions.latest_number() == 0


def test_a_title_equal_to_a_synced_one_is_allowed_and_wins_over_it(rig: Rig) -> None:
    rig.manager.add_answer(
        suggestion(
            title="Ladder loans", answer="Ladders are lent on request at the desk.", keywords=()
        ),
        by="D",
    )

    found = rig.knowledge.search("Ladder loans", limit=2)

    assert [p.entry.id for p in found] == ["approved-1", "S-1"]


def test_a_second_answer_with_an_approved_title_is_refused(rig: Rig) -> None:
    rig.add()

    with pytest.raises(AnswerRefusedError) as refused:
        rig.add(text="Pressure washers can be lent for two days at a time.")

    assert refused.value.rule == "title"


def test_an_answer_the_knowledge_gate_refuses_is_not_saved(rig: Rig) -> None:
    with pytest.raises(AnswerRefusedError) as refused:
        rig.manager.add_answer(
            suggestion(answer="Ask maintenance at washer-desk@example.org for a key."), by="Dana"
        )

    assert refused.value.rule == "secret"
    assert rig.versions.latest_number() == 0


def test_the_whole_knowledge_size_limit_is_checked_before_saving(rig: Rig) -> None:
    rig.config = replace(
        rig.config, knowledge=KnowledgePolicy(answering="whole", whole_max_tokens=40)
    )

    with pytest.raises(AnswerRefusedError) as refused:
        rig.add(text=ANSWER + " " + "A long sentence about the front desk. " * 12)

    assert refused.value.rule == "too_large"
    assert rig.versions.latest_number() == 0


def test_the_whole_knowledge_limit_is_not_asked_of_a_client_that_retrieves(rig: Rig) -> None:
    rig.config = replace(rig.config, knowledge=KnowledgePolicy(whole_max_tokens=1))

    rig.add()

    assert rig.versions.latest_number() == 1


def test_a_known_question_a_change_would_break_refuses_it(rig: Rig) -> None:
    rig.config = replace(
        rig.config, smoke_checks=(SmokeCheck("When do you open?", ("Wednesday",)),)
    )
    rig.failing = {"question 1 is answered without 1 of its phrases"}

    with pytest.raises(AnswerRefusedError) as refused:
        rig.add()

    assert refused.value.rule == "known_question"
    assert rig.versions.latest_number() == 0


def test_a_known_question_that_already_failed_does_not_refuse_every_change(rig: Rig) -> None:
    rig.config = replace(
        rig.config, smoke_checks=(SmokeCheck("When do you open?", ("Wednesday",)),)
    )
    rig.failing = {"question 1 is answered without 1 of its phrases"}
    rig.failing_before = True
    rig.versions.save([], base=0, next_id=1, author="x", note="", source="manual")

    rig.add()

    assert rig.versions.latest_number() == 2


def test_known_questions_are_not_asked_of_a_client_that_names_none(rig: Rig) -> None:
    rig.add()

    assert rig.asked == []


def test_an_answer_written_by_hand_passes_the_suggestion_checks(rig: Rig) -> None:
    with pytest.raises(AnswerRefusedError) as refused:
        rig.manager.add(title="Hi", keywords=[], text="Too short", expires=None, by="Dana")

    assert refused.value.rule == "length"


def test_an_answer_that_names_a_date_expires_after_it_and_is_listed_as_expired(rig: Rig) -> None:
    rig.manager.add(
        title="Is the sale on?",
        keywords=["sale"],
        text="The tool sale runs until 8 May 2026 at the desk.",
        expires=None,
        by="Dana",
    )

    [row] = rig.manager.overview().rows
    assert row.answer.expires == date(2026, 5, 8)
    assert not row.expired
    rig.clock.now = START + timedelta(days=8)
    [later] = rig.manager.overview().rows
    assert later.expired


def test_an_expiry_the_administrator_gives_wins(rig: Rig) -> None:
    saved = rig.manager.add(
        title="Is the roof open?",
        keywords=["roof"],
        text="The roof garden is open on dry days.",
        expires=date(2026, 9, 30),
        by="Dana",
    )

    assert saved.expires == date(2026, 9, 30)


def test_an_answer_nobody_cited_for_ninety_days_is_listed_and_keeping_it_starts_over(
    rig: Rig,
) -> None:
    rig.add()
    rig.clock.now = START + timedelta(days=89)
    assert [r.stale for r in rig.manager.overview().rows] == [False]

    rig.clock.now = START + timedelta(days=91)
    [stale] = rig.manager.overview().rows
    assert (stale.stale, stale.unused_days, stale.last_cited) == (True, 91, None)

    rig.manager.keep("approved-1", by="Dana")
    assert [r.stale for r in rig.manager.overview().rows] == [False]
    rig.clock.now = START + timedelta(days=181)
    assert [r.stale for r in rig.manager.overview().rows] == [True]


def test_a_reply_that_cited_an_answer_starts_its_ninety_days_over(rig: Rig) -> None:
    rig.add()
    rig.clock.now = START + timedelta(days=60)
    rig.manager.record_citations(["approved-1", "H-1"])
    rig.clock.now = START + timedelta(days=120)

    [row] = rig.manager.overview().rows
    assert (row.stale, row.unused_days, row.last_cited) == (
        False,
        60,
        START + timedelta(days=60),
    )
    assert rig.manager.overview().cited_7_days == 0


def test_only_approved_answers_are_counted_as_cited(rig: Rig) -> None:
    rig.add()

    rig.manager.record_citations(["H-1", "S-1", "unknown"])

    assert rig.versions.last_uses() == {}


def test_an_answer_is_edited_with_the_checks_again(rig: Rig) -> None:
    rig.add()

    edited = rig.manager.edit(
        "approved-1",
        title="Do you lend pressure washers?",
        keywords=["washer"],
        text="Yes, pressure washers are lent on the front desk and the yard.",
        expires=None,
        by="Sam",
    )

    assert edited.text.endswith("the yard.")
    assert [e.text for e in rig.knowledge.approved] == [edited.text]
    with pytest.raises(AnswerRefusedError):
        rig.manager.edit(
            "approved-1", title="Opening hours", keywords=["x"], text=ANSWER, expires=None, by="Sam"
        )


def test_editing_or_removing_an_unknown_answer_says_so(rig: Rig) -> None:
    with pytest.raises(AnswerNotFoundError):
        rig.manager.remove("approved-9", by="Dana")
    with pytest.raises(AnswerNotFoundError):
        rig.manager.keep("approved-9", by="Dana")


def test_a_removed_answer_leaves_the_knowledge_and_its_number_is_never_reused(rig: Rig) -> None:
    rig.add()
    rig.manager.remove("approved-1", by="Dana")
    assert [e.id for e in rig.knowledge.entries] == ["H-1", "S-1"]

    again = rig.add(title="Do you lend ladders?", text="Ladders under three metres are lent.")

    assert again.id == "approved-2"


def test_a_removal_is_never_refused_by_a_rule_added_since_the_others_were_saved(rig: Rig) -> None:
    """The captain's ruling on INC-139's review: a removal only narrows what is said."""
    rig.add()
    rig.add(title="Do you lend ladders?", text="Ladders under three metres are lent.")
    rig.config = replace(rig.config, knowledge=KnowledgePolicy(deny=(r"(?i)pressure washer",)))
    with pytest.raises(AnswerRefusedError):
        rig.add(title="Do you lend hoses?", text="Hoses are lent with the washer.")

    rig.manager.remove("approved-2", by="Dana")

    assert [a.id for a in rig.manager.answers()] == ["approved-1"]


def test_an_earlier_version_is_restored_as_a_new_version(rig: Rig) -> None:
    rig.add()
    rig.manager.remove("approved-1", by="Dana")

    restored = rig.manager.restore(1, by="Sam")

    assert (restored.number, restored.source, restored.note) == (3, "restore", "restored version 1")
    assert [a.id for a in rig.manager.answers()] == ["approved-1"]
    assert [e.id for e in rig.knowledge.entries] == ["H-1", "approved-1", "S-1"]
    with pytest.raises(AnswerNotFoundError):
        rig.manager.restore(9, by="Sam")


def test_a_restored_answer_is_checked_again_as_the_rules_are_now(rig: Rig) -> None:
    rig.add()
    rig.manager.remove("approved-1", by="Dana")
    rig.config = replace(rig.config, knowledge=KnowledgePolicy(deny=(r"(?i)pressure washer",)))

    with pytest.raises(AnswerRefusedError) as refused:
        rig.manager.restore(1, by="Sam")

    assert refused.value.rule == "secret"


def test_restoring_an_answer_that_still_exists_under_a_title_a_file_now_has_is_refused(
    rig: Rig,
) -> None:
    """The version was saved before a hand-written answer took its title."""
    old = ApprovedAnswer("approved-1", "Opening hours", ("hours",), ANSWER, None, "Dana", START)
    rig.versions.save([old], base=0, next_id=2, author="Dana", note="", source="manual")
    rig.manager.edit(
        "approved-1", title="washer loans", keywords=["washer"], text=ANSWER, expires=None, by="Sam"
    )

    with pytest.raises(AnswerRefusedError) as refused:
        rig.manager.restore(1, by="Sam")

    assert refused.value.rule == "hand_written_title"
    assert rig.versions.latest_number() == 2


def test_two_administrators_saving_at_once_keep_both_answers(rig: Rig) -> None:
    """The second save finds its base stale, reads the newest version and applies again."""
    real = rig.versions.save
    raced = {"done": False}

    def save_after_another(*args: object, **kwargs: object) -> AnswersVersion:
        if not raced["done"]:
            raced["done"] = True
            real(
                [
                    ApprovedAnswer(
                        "approved-1",
                        "Do you lend ladders?",
                        ("ladder",),
                        "Ladders are lent.",
                        None,
                        "Sam",
                        START,
                        None,
                    )
                ],
                base=0,
                next_id=2,
                author="Sam",
                note="",
                source="manual",
            )
            raise AnswersConflict(0, 1)
        return real(*args, **kwargs)  # type: ignore[arg-type]

    rig.versions.save = save_after_another  # type: ignore[method-assign]

    rig.add()

    assert [a.id for a in rig.manager.answers()] == ["approved-1", "approved-2"]


def test_the_export_of_a_version_is_markdown_and_an_unknown_version_is_none(rig: Rig) -> None:
    rig.add()

    text = rig.manager.export(1)

    assert text is not None
    assert "## approved-1 Do you lend pressure washers?" in text
    assert rig.manager.export(5) is None
    assert rig.manager.export() == text
