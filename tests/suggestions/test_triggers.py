"""Which person's reply counts, driven through the real pipeline and draft review.

Intent: INC-134's plan - only a reply after a hand-off for missing knowledge, a person's own
reply after a discarded held draft, a held draft sent edited, and a reply after an answer the
assistant sent alone count; categories the table gives people, outages and caps never do.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from inbox_core.messages import make_sender_key
from inbox_core.suggestions import count_edited_send, record_hand_off_code
from inbox_core.testing.fakes import FakeClassifier, signals
from tests.helpers import ADDRESS, message
from tests.suggestions.support import ASKED, DRAFT_TEXT, EDITED_TEXT, after, sql_or_memory
from tests.test_pipeline import config, harness
from tests.test_store import Clock

SENDER = make_sender_key(ADDRESS)
HOURS = "What are your opening hours on Saturday?"
CLOSING = "What time do you close on Saturday?"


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


def rows(store: Any) -> dict[str, str]:
    """Trigger by conversation for every counted reply."""
    return {str(v.conversation_id): v.trigger for v in store.list()}


def test_a_reply_after_a_hand_off_for_missing_knowledge_counts(store: Any) -> None:
    h = harness(store=store, suggestions=store)
    assert h.pipeline.process(message(ASKED)).decision == "handed_off"
    h.pipeline.person_replied("web", "conv-1", SENDER, message_id="agent-1")
    [view] = store.list()
    assert (view.trigger, view.status, view.reason_code) == (
        "handoff_gap",
        "candidate",
        "low_score",
    )


@pytest.mark.parametrize(
    ("code", "kept"),
    [("low_score", True), ("nothing_cited", True), ("retrieval_failed", False), ("", False)],
)
def test_only_a_missing_knowledge_code_is_remembered(store: Any, code: str, kept: bool) -> None:
    store.conversation_for("web", "t", SENDER)
    record_hand_off_code(store, message_id=1, conversation_id=1, code=code)
    assert (store.handoff_code(1) is not None) is kept


@pytest.mark.parametrize(
    "setup",
    ["table_gives_it_to_people", "classifier_down", "asks_for_a_person"],
)
def test_a_hand_off_that_is_not_missing_knowledge_never_counts(store: Any, setup: str) -> None:
    if setup == "table_gives_it_to_people":
        classifier = FakeClassifier(default=signals("refund"))
    elif setup == "classifier_down":
        classifier = FakeClassifier(fail_with=RuntimeError("down"))
    else:
        classifier = FakeClassifier(default=signals("faq", asks_for_human=True))
    h = harness(store=store, suggestions=store, classifier=classifier)
    assert h.pipeline.process(message(HOURS)).decision == "handed_off"
    h.pipeline.person_replied("web", "conv-1", SENDER, message_id="agent-1")
    assert store.list() == ()


def test_a_reply_with_nothing_before_it_never_counts(store: Any) -> None:
    h = harness(store=store, suggestions=store)
    h.pipeline.person_replied("web", "conv-1", SENDER, message_id="agent-1")
    assert store.list() == ()


def test_a_reply_after_a_discarded_held_draft_counts(store: Any) -> None:
    h = harness(store=store, suggestions=store, client=config("draft"))
    assert h.pipeline.process(message(HOURS)).decision == "answer_held"
    [held] = store.held_for_review(1)
    h.pipeline.drafts.discard(held.id, reviewer="chatwoot-user:5")
    h.pipeline.person_replied("web", "conv-1", SENDER, message_id="agent-1")
    [view] = store.list()
    assert view.trigger == "discarded_own"


def test_a_draft_sent_as_written_never_counts(store: Any) -> None:
    h = harness(store=store, suggestions=store, client=config("draft"))
    h.pipeline.process(message(HOURS))
    [held] = store.held_for_review(1)
    h.pipeline.drafts.send(held.id, reviewer="chatwoot-user:5")
    h.pipeline.person_replied("web", "conv-1", SENDER, message_id="agent-1")
    assert store.list() == ()


def test_a_held_draft_sent_edited_counts_with_the_draft_it_replaced(
    store: Any, clock: Clock
) -> None:
    h = harness(store=store, suggestions=store, client=config("draft"))
    h.pipeline.process(message(HOURS))
    [held] = store.held_for_review(1)
    original = h.pipeline.drafts.get(held.id).text
    sent = h.pipeline.drafts.send(held.id, reviewer="chatwoot-user:5", text=EDITED_TEXT)
    assert sent.outcome == "sent_edited"
    assert count_edited_send(
        store, store, draft_id=held.id, original=original, at=clock.now.replace(tzinfo=None)
    )
    [view] = store.list()
    assert (view.trigger, view.status) == ("edited_fact", "candidate")
    after(clock, 25)
    due = store.due(clock.now.replace(tzinfo=None), quiet_hours=24)
    assert [c.original for c in due] == [original]


def test_an_edit_in_a_conversation_that_already_counted_adds_nothing(
    store: Any, clock: Clock
) -> None:
    h = harness(store=store, suggestions=store)
    h.pipeline.process(message(ASKED))
    h.pipeline.person_replied("web", "conv-1", SENDER, message_id="agent-1")
    assert not count_edited_send(
        store, store, draft_id=1, original=DRAFT_TEXT, at=clock.now.replace(tzinfo=None)
    )
    assert len(store.list()) == 1


def test_a_reply_after_an_answer_the_assistant_sent_alone_counts(store: Any) -> None:
    h = harness(store=store, suggestions=store)
    assert h.pipeline.process(message(HOURS)).decision == "answered"
    h.pipeline.person_replied("web", "conv-1", SENDER, message_id="agent-1")
    [view] = store.list()
    assert view.trigger == "after_auto"


def test_a_conversation_counts_once_and_a_later_reply_moves_the_quiet_period(
    store: Any, clock: Clock
) -> None:
    h = harness(store=store, suggestions=store)
    h.pipeline.process(message(ASKED))
    h.pipeline.person_replied("web", "conv-1", SENDER, message_id="agent-1")
    [first] = store.list()
    after(clock, 5)
    h.pipeline.person_replied("web", "conv-1", SENDER, message_id="agent-2")
    [second] = store.list()
    assert second.id == first.id
    assert second.last_reply_at > first.last_reply_at


def test_a_reply_over_a_draft_still_held_counts_for_nothing(store: Any) -> None:
    # An answer went out alone, then a later question was held as a draft: a person writing
    # in Chatwoot over that draft is not a correction of the earlier answer.
    first = harness(store=store, suggestions=store, client=config("auto"))
    assert first.pipeline.process(message(HOURS)).decision == "answered"
    later = harness(
        store=store, suggestions=store, client=config("draft", max_bot_replies_per_conversation=3)
    )
    assert later.pipeline.process(message(CLOSING, message_id="msg-2")).decision == "answer_held"
    later.pipeline.person_replied("web", "conv-1", SENDER, message_id="agent-1")
    assert store.list() == ()
