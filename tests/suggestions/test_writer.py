"""Writing a suggestion: when it is due, what it keeps, and what stops it.

Intent: INC-134's plan - write on resolve or 24 hours after the person's last reply, one model
call, a failure keeps nothing, a repeat joins a waiting suggestion, a rejected question is
skipped for 90 days, a close match to an entry is flagged, at most one per conversation.
"""

from __future__ import annotations

import dataclasses
import logging
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from inbox_core.knowledge import InMemoryRetriever, KnowledgeEntry
from inbox_core.messages import make_sender_key
from inbox_core.store import as_naive_utc
from inbox_core.suggestions import SuggestionWriter
from inbox_core.suggestions.admin import SuggestionAdmin
from tests.helpers import ADDRESS, bike_config, message
from tests.suggestions.support import (
    ASKED,
    EDITED_TEXT,
    REPLY,
    FakeEvidence,
    FakeSuggester,
    after,
    draft_of,
    sql_or_memory,
)
from tests.test_pipeline import ENTRIES, config, harness
from tests.test_store import Clock

SENDER = make_sender_key(ADDRESS)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture(params=["memory", "sqlalchemy"])
def store(request: pytest.FixtureRequest, tmp_path: Path, clock: Clock) -> Any:
    built = sql_or_memory(str(request.param), tmp_path, clock)
    yield built
    close = getattr(built, "close", None)
    if close:
        close()


class World:
    """A store with one conversation whose reply counted, and a writer over it."""

    def __init__(self, store: Any, clock: Clock, **writer: Any) -> None:
        self.store = store
        self.clock = clock
        self.suggester = writer.pop("suggester", None) or FakeSuggester()
        self.evidence = writer.pop("evidence", None) or FakeEvidence()
        self.h = harness(
            store=store, suggestions=store, client=config("draft"), clock=lambda: clock.now
        )
        self.writer = SuggestionWriter(
            suggestions=store,
            store=store,
            suggester=self.suggester,
            evidence=self.evidence,
            config=lambda: bike_config(),
            cipher=store._cipher,
            clock=lambda: clock.now,
            **writer,
        )

    def hand_off(self, thread: str = "conv-1", text: str = ASKED, agent: str = "agent-1") -> int:
        """A question the knowledge lacks, and a person's reply to it."""
        self.h.pipeline.process(message(text, thread=thread, message_id=f"v-{thread}"))
        self.h.pipeline.person_replied("web", thread, SENDER, message_id=agent)
        conversation = self.store.find_conversation("web", thread)
        return int(conversation.id)

    def sweep(self, hours: float = 25) -> dict[str, int]:
        after(self.clock, hours)
        return self.writer.write_due().to_dict()


def test_a_reply_is_written_once_the_conversation_has_been_quiet_for_a_day(
    store: Any, clock: Clock
) -> None:
    w = World(store, clock)
    w.hand_off()
    assert w.writer.write_due().to_dict() == {}
    assert w.sweep(23) == {}
    assert w.sweep(2) == {"waiting": 1}
    [view] = store.list("waiting")
    assert view.title == "Do you rent out cargo bikes?"
    assert view.keywords == ("cargo", "rent", "weekend")
    assert view.trigger == "handoff_gap"
    assert view.asked_count == 1


def test_a_resolved_conversation_is_written_at_once(store: Any, clock: Clock) -> None:
    w = World(store, clock)
    conversation_id = w.hand_off()
    assert store.mark_resolved(conversation_id, as_naive_utc(clock.now))
    assert w.writer.write_due().to_dict() == {"waiting": 1}


def test_the_model_is_called_once_and_is_given_the_handed_off_words_and_the_persons(
    store: Any, clock: Clock
) -> None:
    w = World(store, clock)
    w.hand_off()
    w.sweep()
    assert w.suggester.calls == 1
    request = w.suggester.last
    assert request is not None
    assert (request.question, request.replies, request.trigger) == (
        ASKED,
        (REPLY,),
        "handoff_gap",
    )
    assert w.evidence.asked == [("conv-1", "v-conv-1")]
    assert w.sweep(48) == {}
    assert w.suggester.calls == 1


@pytest.mark.parametrize(
    ("changes", "rule"),
    [
        ({"one_off": True}, "one_off"),
        ({"answer": "Yes, cargo bikes can be rented for 55 dollars a day."}, "amount"),
        ({"title": "Does Visitor Example rent cargo bikes?"}, "names"),
    ],
)
def test_a_failure_keeps_nothing_and_names_only_the_rule(
    store: Any,
    clock: Clock,
    changes: dict[str, Any],
    rule: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    w = World(store, clock, suggester=FakeSuggester(draft=draft_of(**changes)))
    w.hand_off()
    with caplog.at_level(logging.DEBUG):
        assert w.sweep() == {rule: 1}
    [view] = store.list("skipped")
    assert (view.skip_rule, view.title, view.answer, view.keywords) == (rule, None, None, ())
    assert "cargo" not in caplog.text
    assert "dollars" not in caplog.text


def test_a_model_that_is_down_is_tried_again_and_then_given_up_on(store: Any, clock: Clock) -> None:
    w = World(store, clock, suggester=FakeSuggester(fail=True))
    w.hand_off()
    assert w.sweep() == {"retry": 1}
    assert w.sweep(1) == {"retry": 1}
    assert w.sweep(1) == {"model_unavailable": 1}
    assert store.list("waiting") == ()


def test_history_that_cannot_be_read_is_retried(store: Any, clock: Clock) -> None:
    w = World(store, clock, evidence=FakeEvidence(unavailable=True))
    w.hand_off()
    assert w.sweep() == {"retry": 1}
    assert w.suggester.calls == 0


def test_a_conversation_where_no_person_wrote_in_the_history_keeps_nothing(
    store: Any, clock: Clock
) -> None:
    w = World(store, clock, evidence=FakeEvidence(replies=()))
    w.hand_off()
    assert w.sweep() == {"no_reply_text": 1}
    assert w.suggester.calls == 0


def test_the_same_question_from_another_person_joins_the_waiting_suggestion(
    store: Any, clock: Clock
) -> None:
    w = World(store, clock)
    w.hand_off("conv-1")
    w.hand_off("conv-2", text="Can I rent a cargo bike this weekend?", agent="agent-2")
    assert w.sweep() == {"waiting": 1, "joined": 1}
    [waiting] = store.list("waiting")
    assert waiting.asked_count == 2


def test_an_unlike_question_is_its_own_suggestion(store: Any, clock: Clock) -> None:
    w = World(store, clock)
    w.hand_off("conv-1")
    w.sweep()
    w.suggester.draft = draft_of(
        title="Do you fix electric bikes?",
        keywords=("electric", "battery", "repair"),
        answer="Yes, we repair electric bikes and test their batteries in the workshop.",
    )
    w.evidence.replies = (
        "Yes, we repair electric bikes and test their batteries in the workshop.",
    )
    w.hand_off("conv-2", text="Do you fix electric bikes?", agent="agent-2")
    assert w.sweep() == {"waiting": 1}
    assert len(store.list("waiting")) == 2


def test_a_question_rejected_in_the_last_90_days_is_skipped_and_later_is_not(
    store: Any, clock: Clock
) -> None:
    w = World(store, clock)
    w.hand_off("conv-1")
    w.sweep()
    [first] = store.list("waiting")
    admin = SuggestionAdmin(
        store, config=lambda: bike_config(), cipher=store._cipher, clock=lambda: clock.now
    )
    admin.reject(first.id, reason="wrong", by="chatwoot-user:5")
    w.hand_off("conv-2", agent="agent-2")
    assert w.sweep(24 * 30) == {"rejected_before": 1}
    w.hand_off("conv-3", agent="agent-3")
    after(clock, 24 * 91)
    assert w.writer.write_due().to_dict() == {"waiting": 1}


def test_a_close_match_to_an_existing_entry_is_flagged_with_its_id(
    store: Any, clock: Clock
) -> None:
    entries = (*ENTRIES, KnowledgeEntry("KB-09", "Cargo bike rental", "Rent cargo bikes here."))
    w = World(store, clock, retriever=lambda: InMemoryRetriever(entries))
    w.hand_off()
    w.sweep()
    [view] = store.list("waiting")
    assert view.similar_entry == "KB-09"


def test_an_edited_draft_is_written_only_when_the_edit_added_a_fact(
    store: Any, clock: Clock
) -> None:
    w = World(store, clock, suggester=FakeSuggester(draft=draft_of(fact="none")))
    w.h.pipeline.process(message("What are your opening hours on Saturday?"))
    [held] = store.held_for_review(1)
    original = w.h.pipeline.drafts.get(held.id).text
    w.h.pipeline.drafts.send(held.id, reviewer="chatwoot-user:5", text=EDITED_TEXT)
    from inbox_core.suggestions import count_edited_send

    count_edited_send(store, store, draft_id=held.id, original=original, at=as_naive_utc(clock.now))
    assert w.sweep() == {"no_fact_change": 1}
    assert w.suggester.last is not None
    assert w.suggester.last.original == original
    assert w.suggester.last.replies == (EDITED_TEXT,)


def test_a_reworded_question_is_still_skipped_while_the_rejected_text_is_kept(
    store: Any, clock: Clock
) -> None:
    w = World(store, clock)
    w.hand_off("conv-1")
    w.sweep()
    [first] = store.list("waiting")
    admin = SuggestionAdmin(
        store, config=bike_config, cipher=store._cipher, clock=lambda: clock.now
    )
    admin.reject(first.id, reason="wrong", by="chatwoot-user:5")
    w.suggester.draft = draft_of(title="Can a weekend cargo bike hire be arranged?")
    w.hand_off("conv-2", agent="agent-2")
    assert w.sweep(24) == {"rejected_before": 1}


def test_an_edit_reads_dates_in_the_clients_own_zone(store: Any, clock: Clock) -> None:
    """It is 1 May in UTC but already 2 May in Auckland, so "tomorrow" is 3 May there."""
    w = World(store, clock)
    w.hand_off("conv-1")
    w.sweep()
    [first] = store.list("waiting")
    clock.now = datetime(2026, 5, 1, 20, 0, tzinfo=UTC)
    base = bike_config()
    config = dataclasses.replace(
        base, delivery=dataclasses.replace(base.delivery, timezone="Pacific/Auckland")
    )
    admin = SuggestionAdmin(store, config=lambda: config, cipher=store._cipher, clock=clock)
    edited = admin.edit(
        first.id,
        title=first.title,
        keywords=first.keywords,
        answer="Yes, cargo bikes can be rented for 40 dollars a day, but we are closed tomorrow.",
        by="chatwoot-user:5",
    )
    assert edited.expires_on == date(2026, 5, 3)
