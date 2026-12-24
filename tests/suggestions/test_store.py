"""What the store keeps of a suggestion: ciphertext only, erased by retention and by person.

Intent: INC-134's plan - an encrypted table erased by retention and one-person erasure; a
rejected question stays skipped by its keyed hash alone.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from inbox_core.messages import make_sender_key
from inbox_core.store import as_naive_utc
from inbox_core.suggestions import SuggestionWriter
from inbox_core.suggestions.admin import SuggestionAdmin
from tests.helpers import ADDRESS, bike_config, message
from tests.suggestions.support import (
    ASKED,
    FakeEvidence,
    FakeSuggester,
    after,
    draft_of,
    sql_or_memory,
)
from tests.test_pipeline import config, harness
from tests.test_store import Clock

SENDER = make_sender_key(ADDRESS)
OTHER = make_sender_key("another@example.com")


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture(params=["memory", "sqlalchemy"])
def kind(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture
def store(kind: str, tmp_path: Path, clock: Clock) -> Any:
    built = sql_or_memory(kind, tmp_path, clock)
    yield built
    close = getattr(built, "close", None)
    if close:
        close()


ELECTRIC = draft_of(
    title="Do you fix electric bikes?",
    keywords=("electric", "battery", "repair"),
    answer="Yes, we repair electric bikes and test their batteries in the workshop.",
)


def written(
    store: Any,
    clock: Clock,
    *,
    thread: str = "conv-1",
    address: str = ADDRESS,
    draft: Any = None,
) -> int:
    """A waiting suggestion from one person's conversation; its id."""
    h = harness(store=store, suggestions=store, client=config("draft"), clock=lambda: clock.now)
    h.pipeline.process(message(ASKED, thread=thread, message_id=f"v-{thread}", address=address))
    h.pipeline.person_replied("web", thread, make_sender_key(address), message_id=f"a-{thread}")
    after(clock, 25)
    writer = SuggestionWriter(
        suggestions=store,
        store=store,
        suggester=FakeSuggester(draft=draft or draft_of()),
        evidence=FakeEvidence(
            replies=("Yes, we repair electric bikes and test their batteries in the workshop.",)
            if draft
            else FakeEvidence().replies
        ),
        config=bike_config,
        cipher=store._cipher,
        clock=lambda: clock.now,
    )
    assert writer.write_due().to_dict() == {"waiting": 1}
    return int(max(v.id for v in store.list("waiting")))


def admin(store: Any, clock: Clock) -> SuggestionAdmin:
    return SuggestionAdmin(store, config=bike_config, cipher=store._cipher, clock=lambda: clock.now)


def test_a_suggestion_reads_back_whole(store: Any, clock: Clock) -> None:
    suggestion = written(store, clock)
    view = store.get(suggestion)
    assert (view.title, view.keywords, view.status) == (
        "Do you rent out cargo bikes?",
        ("cargo", "rent", "weekend"),
        "waiting",
    )
    assert view.answer is not None
    assert "40 dollars" in view.answer


def test_the_database_holds_the_suggestion_only_as_ciphertext(tmp_path: Path, clock: Clock) -> None:
    built = sql_or_memory("sqlalchemy", tmp_path, clock)
    try:
        written(built, clock)
        from inbox_core.store.sqlalchemy import suggestions

        with built._engine.connect() as connection:
            [row] = connection.execute(select(suggestions)).mappings().all()
        texts = [v for k, v in row.items() if k.endswith("_encrypted") and v is not None]
        assert len(texts) == 3
        for value in texts:
            assert "cargo" not in value
            assert "dollars" not in value
        raw = (tmp_path / "store.db").read_bytes()
        assert b"cargo bikes" not in raw
    finally:
        built.close()


def test_erasing_a_person_deletes_what_was_not_decided(store: Any, clock: Clock) -> None:
    written(store, clock)
    store.erase_sender(SENDER)
    assert store.list() == ()


def test_erasing_a_person_leaves_another_persons_suggestion(store: Any, clock: Clock) -> None:
    written(store, clock)
    written(store, clock, thread="conv-2", address="another@example.com", draft=ELECTRIC)
    store.erase_sender(OTHER)
    [kept] = store.list("waiting")
    assert kept.title == "Do you rent out cargo bikes?"


def held(store: Any, suggestion: int) -> tuple[str, bool, int]:
    """The row's sender key, whether it still holds an original draft, and its conversation."""
    if hasattr(store, "_engine"):
        from inbox_core.store.sqlalchemy import suggestions

        with store._engine.connect() as connection:
            row = (
                connection.execute(select(suggestions).where(suggestions.c.id == suggestion))
                .mappings()
                .one()
            )
        return row["sender_key"], row["original_encrypted"] is not None, row["conversation_id"]
    row = store._suggestions[suggestion]
    return row.sender_key, row.original is not None, row.conversation_id


def plant_original(store: Any, suggestion: int) -> None:
    """Give the row the draft an edited send keeps, so erasure has one to remove."""
    sealed = store._cipher.encrypt(
        "Thanks for asking. We open Tuesday.", "inbox_suggestions.original"
    )
    if hasattr(store, "_engine"):
        from sqlalchemy import update

        from inbox_core.store.sqlalchemy import suggestions

        with store._engine.begin() as connection:
            connection.execute(
                update(suggestions)
                .where(suggestions.c.id == suggestion)
                .values(original_encrypted=sealed)
            )
    else:
        store._suggestions[suggestion].original = sealed


def test_a_rejected_question_loses_its_text_and_person_but_stays_skipped(
    store: Any, clock: Clock
) -> None:
    suggestion = written(store, clock)
    admin(store, clock).reject(suggestion, reason="wrong", by="chatwoot-user:5")
    digests = store.get(suggestion)
    plant_original(store, suggestion)
    conversation = held(store, suggestion)[2]
    assert held(store, suggestion)[:2] == (SENDER, True)
    store.erase_sender(SENDER)
    assert held(store, suggestion) == ("", False, conversation)
    erased = store.get(suggestion)
    assert erased is not None
    assert (erased.title, erased.answer, erased.keywords) == (None, None, ())
    assert digests.status == "rejected"
    from inbox_core.suggestions.checks import digests_of

    assert store.rejected_since(
        digests_of(store._cipher, "Do you rent out cargo bikes?"),
        as_naive_utc(clock.now) - timedelta(days=1),
    )


def test_an_approved_answer_stays_but_is_cut_from_the_person(store: Any, clock: Clock) -> None:
    suggestion = written(store, clock)

    class Home:
        def add_answer(self, found: Any, *, by: str) -> None:
            return None

    approving = SuggestionAdmin(
        store, config=bike_config, cipher=store._cipher, home=Home(), clock=lambda: clock.now
    )
    approving.approve(suggestion, by="chatwoot-user:5")
    plant_original(store, suggestion)
    conversation = held(store, suggestion)[2]
    assert held(store, suggestion)[:2] == (SENDER, True)
    store.erase_sender(SENDER)
    assert held(store, suggestion) == ("", False, conversation)
    kept = store.get(suggestion)
    assert kept is not None
    assert kept.status == "approved"
    assert kept.title == "Do you rent out cargo bikes?"


def test_retention_deletes_old_suggestions_and_rejected_hashes_after_90_days(
    store: Any, clock: Clock
) -> None:
    waiting = written(store, clock)
    rejected = written(store, clock, thread="conv-9", draft=ELECTRIC)
    admin(store, clock).reject(rejected, reason="one_off", by="chatwoot-user:5")
    store.erase_content_before(as_naive_utc(clock.now) + timedelta(days=1))
    assert store.get(waiting) is None
    erased = store.get(rejected)
    assert erased is not None
    assert erased.title is None
    after(clock, 24 * 91)
    store.erase_content_before(as_naive_utc(clock.now) + timedelta(days=1))
    assert store.get(rejected) is None


def test_one_conversation_has_one_row(store: Any, clock: Clock) -> None:
    suggestion = written(store, clock)
    conversation = store.get(suggestion).conversation_id
    assert not store.open_candidate(
        conversation,
        SENDER,
        trigger="handoff_gap",
        reason_code="low_score",
        inbound_message_id=1,
        outbound_message_id=None,
        original=None,
        at=as_naive_utc(clock.now),
    )


def test_activity_counts_what_was_found_and_closed_in_the_window(store: Any, clock: Clock) -> None:
    """The Overview's figures: written plus repeats that joined, approved, and waiting now."""
    first = written(store, clock)
    written(store, clock, thread="conv-2", address="another@example.com", draft=ELECTRIC)
    start = as_naive_utc(clock.now) - timedelta(days=7)
    store.decide(first, "approved", by="Admin", now=clock.now)
    found = store.activity(start, as_naive_utc(clock.now))
    assert (found.found, found.closed, found.waiting) == (2, 1, 1)
    later = store.activity(
        as_naive_utc(clock.now) + timedelta(days=1), as_naive_utc(clock.now) + timedelta(days=8)
    )
    assert (later.found, later.closed, later.waiting) == (0, 0, 1)
