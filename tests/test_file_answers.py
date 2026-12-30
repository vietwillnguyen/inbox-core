"""Editing and removing an answer of the organisation's own file from the console.

Intent: INC-195's plan, part file-answers - the file's answers are listed with the console's own;
an edit is saved in the answers store as the console's version and used in the file entry's place
at once; Remove hides the file's entry the same way; both pass the checks every console answer
passes and record who and when; "Use the file's version" drops the console's version; a newer text
in the file leaves the console's version in use and says so; a file that drops the entry leaves
an ordinary answer; the export carries the console's versions under the file entries' ids; with no
console version a file answer behaves as before.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import date

import pytest

from inbox_core.approved_answers import ApprovedAnswer
from inbox_core.approved_service import AnswerNotFoundError, AnswerRefusedError, ApprovedAnswers
from inbox_core.config import KnowledgePolicy, SmokeCheck
from inbox_core.knowledge import KnowledgeEntry, parse_markdown_knowledge
from inbox_core.knowledge.live import LiveKnowledge
from tests.test_approved_service import HAND, Rig, rig

__all__ = ["rig"]

NEW_HOURS = "Open Tuesday to Saturday, nine to five."


def edit(rig: Rig, text: str = NEW_HOURS, title: str = "Opening hours") -> ApprovedAnswer:
    return rig.manager.edit_file(
        "H-1", title=title, keywords=["hours"], text=text, expires=None, by="Dana"
    )


def used(rig: Rig, query: str = "Opening hours") -> list[str]:
    return [p.entry.text for p in rig.knowledge.search(query, limit=3)]


def test_a_file_answer_with_no_console_version_is_listed_and_used_as_written(rig: Rig) -> None:
    [row] = rig.manager.file_answers()

    assert (row.entry.id, row.state, row.newer_in_file) == ("H-1", "file", False)
    assert used(rig)[0] == HAND.text
    assert rig.versions.latest_number() == 0


def test_an_edit_is_used_in_the_file_entrys_place_at_once_and_records_who_and_when(
    rig: Rig,
) -> None:
    saved = edit(rig)

    assert used(rig)[0] == NEW_HOURS
    assert HAND.text not in used(rig)
    assert [e.id for e in rig.knowledge.entries] == ["H-1", "S-1"]
    [row] = rig.manager.file_answers()
    assert row.answer is not None
    assert (row.state, row.answer.by, row.answer.at) == ("edited", "Dana", rig.clock.now)
    data = rig.manager.file_data(row)
    assert (data["state"], data["answer"], data["file_answer"]) == ("edited", NEW_HOURS, HAND.text)
    version = rig.versions.current()
    assert version is not None
    assert (version.author, version.source) == ("Dana", "manual")
    assert version.changed == (saved.id,)


def test_editing_again_changes_the_console_version_and_adds_no_second_one(rig: Rig) -> None:
    first = edit(rig)

    second = edit(rig, text="Open daily, ten to two.")

    assert second.id == first.id
    assert [a.text for a in rig.manager.answers()] == ["Open daily, ten to two."]
    assert rig.versions.latest_number() == 2


def test_removing_hides_the_file_entry_and_keeps_a_record(rig: Rig) -> None:
    rig.manager.hide_file("H-1", by="Sam")

    assert HAND.text not in used(rig)
    assert [e.id for e in rig.knowledge.entries] == ["S-1"]
    [row] = rig.manager.file_answers()
    assert row.answer is not None
    assert (row.state, row.answer.by) == ("removed", "Sam")
    assert rig.manager.overview().rows == ()


def test_an_edit_may_keep_the_file_entrys_own_title_but_not_another_file_entrys(
    rig: Rig,
) -> None:
    other = KnowledgeEntry("H-2", "Parking", "Park behind the hall.")
    rig.knowledge = rig.manager._live = LiveKnowledge([HAND, other], [], answers=rig.versions)

    edit(rig)
    with pytest.raises(AnswerRefusedError) as refused:
        edit(rig, title="parking")

    assert refused.value.rule == "hand_written_title"


def test_no_other_answer_may_take_the_title_of_a_file_entry_the_console_took_over(
    rig: Rig,
) -> None:
    edit(rig, title="when do you open?")

    with pytest.raises(AnswerRefusedError) as refused:
        rig.add(title="opening hours")

    assert refused.value.rule == "hand_written_title"


def test_an_edit_passes_the_secret_check(rig: Rig) -> None:
    with pytest.raises(AnswerRefusedError) as refused:
        edit(rig, text="Ask the desk at washer-desk@example.org for a key.")

    assert refused.value.rule == "secret"
    assert rig.versions.latest_number() == 0
    assert used(rig)[0] == HAND.text


def test_an_edit_that_is_too_short_is_refused(rig: Rig) -> None:
    with pytest.raises(AnswerRefusedError) as refused:
        edit(rig, text="Hi")

    assert refused.value.rule == "length"


def test_an_edit_passes_the_whole_knowledge_size_limit(rig: Rig) -> None:
    rig.config = replace(
        rig.config, knowledge=KnowledgePolicy(answering="whole", whole_max_tokens=40)
    )

    with pytest.raises(AnswerRefusedError) as refused:
        edit(rig, text=NEW_HOURS + " A long sentence about the front desk. " * 12)

    assert refused.value.rule == "too_large"


def test_an_edit_and_a_removal_are_refused_when_they_break_a_known_question(rig: Rig) -> None:
    rig.config = replace(
        rig.config, smoke_checks=(SmokeCheck("When do you open?", ("Wednesday",)),)
    )

    def ask(config: object, entries: object, replaced: Mapping[str, str]) -> list[str]:
        """The question passes while the file's own hours are used, and fails otherwise."""
        return [] if not replaced else ["question 1 is answered without 1 of its phrases"]

    rig.manager._known = ask

    with pytest.raises(AnswerRefusedError) as edited:
        edit(rig)
    with pytest.raises(AnswerRefusedError) as removed:
        rig.manager.hide_file("H-1", by="Sam")

    assert (edited.value.rule, removed.value.rule) == ("known_question", "known_question")
    assert rig.versions.latest_number() == 0


def test_known_questions_are_asked_with_the_file_entry_replaced(rig: Rig) -> None:
    seen: list[dict[str, str]] = []
    rig.config = replace(rig.config, smoke_checks=(SmokeCheck("When?", ("x",)),))

    def ask(config: object, entries: object, replaced: Mapping[str, str]) -> list[str]:
        seen.append(dict(replaced))
        return []

    rig.manager._known = ask

    saved = edit(rig)

    assert seen[0] == {"H-1": saved.id}


def test_use_the_files_version_drops_the_console_version(rig: Rig) -> None:
    edit(rig)

    rig.manager.use_file("H-1", by="Dana")

    assert used(rig)[0] == HAND.text
    assert rig.manager.answers() == ()
    [row] = rig.manager.file_answers()
    assert row.state == "file"


def test_use_the_files_version_brings_back_a_removed_entry(rig: Rig) -> None:
    rig.manager.hide_file("H-1", by="Sam")

    rig.manager.use_file("H-1", by="Sam")

    assert used(rig)[0] == HAND.text


def test_a_file_entry_that_does_not_exist_cannot_be_edited_removed_or_dropped(rig: Rig) -> None:
    with pytest.raises(AnswerNotFoundError):
        rig.manager.edit_file(
            "nope", title="x y z", keywords=["a"], text=NEW_HOURS, expires=None, by="D"
        )
    with pytest.raises(AnswerNotFoundError):
        rig.manager.hide_file("nope", by="D")
    with pytest.raises(AnswerNotFoundError):
        rig.manager.use_file("H-1", by="D")


def reopened(rig: Rig, hand: list[KnowledgeEntry]) -> ApprovedAnswers:
    """The service started again over the same database with a different file."""
    live = LiveKnowledge(hand, [], answers=rig.versions)
    rig.knowledge = live
    return ApprovedAnswers(
        rig.versions, live, config=lambda: rig.config, known_questions=rig.known, clock=rig.clock
    )


def test_a_newer_text_in_the_file_leaves_the_console_version_in_use_and_says_so(
    rig: Rig,
) -> None:
    edit(rig)
    changed = replace(HAND, text="Open Monday to Friday, eight to four.")

    manager = reopened(rig, [changed])

    assert used(rig)[0] == NEW_HOURS
    [row] = manager.file_answers()
    assert (row.state, row.newer_in_file) == ("edited", True)
    assert manager.file_data(row)["file_answer"] == changed.text


def test_an_unchanged_file_entry_is_not_newer(rig: Rig) -> None:
    edit(rig)

    [row] = reopened(rig, [HAND]).file_answers()

    assert row.newer_in_file is False


def test_a_file_that_drops_the_entry_leaves_the_console_version_as_an_ordinary_answer(
    rig: Rig,
) -> None:
    saved = edit(rig)

    manager = reopened(rig, [])

    assert used(rig)[0] == NEW_HOURS
    assert len(manager.file_answers()) == 0
    [row] = manager.overview().rows
    assert (row.answer.id, row.file_entry) == (saved.id, None)


def test_the_export_carries_console_versions_under_the_file_entrys_id(rig: Rig) -> None:
    edit(rig)
    rig.add()

    text = rig.manager.export()

    assert text is not None
    ids = [e.id for e in parse_markdown_knowledge(text, "the export")]
    assert ids == ["H-1", "approved-2"]
    [first, _] = parse_markdown_knowledge(text, "the export")
    assert first.text == NEW_HOURS


def test_the_export_names_the_file_entries_removed_in_the_console(rig: Rig) -> None:
    rig.manager.hide_file("H-1", by="Sam")

    text = rig.manager.export()

    assert text is not None
    assert "Removed in the console, still in the file: H-1." in text
    assert "\n## " not in text


def test_restoring_an_earlier_version_restores_the_console_version_too(rig: Rig) -> None:
    edit(rig)
    rig.manager.use_file("H-1", by="Dana")
    assert used(rig)[0] == HAND.text

    rig.manager.restore(1, by="Dana")

    assert used(rig)[0] == NEW_HOURS


def test_an_answer_saved_before_this_change_loads_as_an_ordinary_answer() -> None:
    old = {
        "id": "approved-1",
        "title": "Do you lend pressure washers?",
        "keywords": ["washer"],
        "text": "Yes, at the front desk.",
        "expires": None,
        "by": "Dana",
        "at": "2026-05-01T09:00:00",
        "suggestion": 7,
    }

    loaded = ApprovedAnswer.from_json(old)

    assert (loaded.replaces, loaded.hidden, loaded.file_digest) == (None, False, "")
    assert loaded.as_json() == old


def test_the_edited_entry_stays_findable_under_the_file_entrys_id_with_its_url(rig: Rig) -> None:
    hand = KnowledgeEntry("H-1", "Opening hours", HAND.text, url="https://example.com/hours")
    rig.knowledge = rig.manager._live = LiveKnowledge([hand], [], answers=rig.versions)
    saved = edit(rig)

    found = rig.knowledge.by_id()["H-1"]

    assert (found.text, found.url) == (NEW_HOURS, "https://example.com/hours")
    assert [e.id for e in rig.knowledge.approved] == [saved.id]
    assert "approved-1" not in rig.knowledge.by_id()


def test_a_quick_reply_button_on_an_edited_file_entry_still_passes_the_publish_check(
    rig: Rig,
) -> None:
    from inbox_core.config import QuickButton, QuickRepliesPolicy
    from inbox_core.knowledge.live import LiveEntries
    from inbox_core.settings_checks import _quick_replies

    edit(rig)
    config = replace(
        rig.config,
        quick_replies=QuickRepliesPolicy(
            buttons=(
                QuickButton("hours", {"en": "Hours", "es": "Horas"}, entry="H-1", in_welcome=True),
            )
        ),
    )

    class Runtime:
        def knowledge(self) -> LiveEntries:
            return LiveEntries(rig.knowledge)

    result = _quick_replies(config, Runtime(), date(2026, 5, 2))  # type: ignore[arg-type]

    assert result.status == "passed"


def test_the_export_keeps_the_file_entrys_url_line(rig: Rig) -> None:
    hand = KnowledgeEntry("H-1", "Opening hours", HAND.text, url="https://example.com/hours")
    rig.knowledge = rig.manager._live = LiveKnowledge([hand], [], answers=rig.versions)
    edit(rig)

    text = rig.manager.export()

    assert text is not None
    [entry] = parse_markdown_knowledge(text, "the export")
    assert (entry.id, entry.url) == ("H-1", "https://example.com/hours")


def test_an_edited_rows_expiry_follows_the_version_in_use(rig: Rig) -> None:
    expired_file = KnowledgeEntry("H-1", "Opening hours", HAND.text, expires=date(2026, 1, 1))
    rig.knowledge = rig.manager._live = LiveKnowledge([expired_file], [], answers=rig.versions)
    [before] = rig.manager.file_answers()
    saved = rig.manager.edit_file(
        "H-1",
        title="Opening hours",
        keywords=["hours"],
        text=NEW_HOURS,
        expires=date(2030, 1, 1),
        by="D",
    )
    [after] = rig.manager.file_answers()

    assert (before.expired, after.expired) == (True, False)
    assert saved.expires == date(2030, 1, 1)
    assert used(rig)[0] == NEW_HOURS


def test_using_the_files_version_of_an_entry_the_file_dropped_is_refused_and_keeps_the_answer(
    rig: Rig,
) -> None:
    saved = edit(rig)
    manager = reopened(rig, [])

    with pytest.raises(AnswerNotFoundError):
        manager.use_file("H-1", by="Dana")

    assert [a.id for a in manager.answers()] == [saved.id]
    assert rig.versions.latest_number() == 1


def test_a_title_and_keywords_left_as_the_file_has_them_skip_the_shape_checks_only_then(
    rig: Rig,
) -> None:
    long_keywords = tuple(f"word{n}" for n in range(12))
    hand = KnowledgeEntry("H-1", "Opening hours", HAND.text, long_keywords)
    rig.knowledge = rig.manager._live = LiveKnowledge([hand], [], answers=rig.versions)

    saved = rig.manager.edit_file(
        "H-1", title="Opening hours", keywords=list(long_keywords), text=NEW_HOURS,
        expires=None, by="Dana",
    )  # fmt: skip

    assert (saved.title, saved.keywords) == ("Opening hours", long_keywords)
    for title, keywords, rule in (
        ("Opening hours", [*long_keywords, "one more"], "length"),
        ("Opening times", list(long_keywords), "names"),
    ):
        with pytest.raises(AnswerRefusedError) as refused:
            rig.manager.edit_file(
                "H-1", title=title, keywords=keywords, text=NEW_HOURS, expires=None, by="Dana"
            )
        assert refused.value.rule == rule
