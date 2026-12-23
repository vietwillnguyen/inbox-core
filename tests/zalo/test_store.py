"""What the relay keeps, and that none of it is kept readable."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from inbox_core.crypto import DecryptionError, generate_key_entry, parse_keys
from inbox_core.zalo.model import InboundEvent
from inbox_core.zalo.store import ZaloStore, create_schema
from tests.zalo.conftest import Clock

SECRET_WORDS = "my card number question"


def add(store: ZaloStore, name: str = "alpine") -> None:
    store.add_client(
        name,
        "bot",
        account_id=7,
        chatwoot_token="chatwoot-token-value",
        hook_token="hook-token-value",
        bot_token="bot-token-value",
        bot_secret="bot-secret-value",
    )


def test_tokens_and_queued_text_are_unreadable_in_the_database_file(
    store: ZaloStore, tmp_path: Path
) -> None:
    add(store)
    store.enqueue(
        "alpine",
        InboundEvent(kind="text", user_id="u-1", message_id="m-1", sent_at_ms=1, text=SECRET_WORDS),
    )
    store.replace_oa_tokens(
        "alpine",
        oa_id="o-1",
        access="access-value",
        refresh="refresh-value",
        expires_at=datetime(2027, 1, 1, tzinfo=UTC).replace(tzinfo=None),
    )
    with closing(sqlite3.connect(tmp_path / "zalo.db")) as db:
        rows = [*db.execute("select * from zalo_clients"), *db.execute("select * from zalo_events")]
    raw = b"".join(str(row).encode() for row in rows)
    for plain in (
        "chatwoot-token-value",
        "hook-token-value",
        "bot-token-value",
        "bot-secret-value",
        "access-value",
        "refresh-value",
        SECRET_WORDS,
    ):
        assert plain.encode() not in raw
    client = store.get_client("alpine")
    assert client is not None
    assert (client.bot_token, client.oa_refresh) == ("bot-token-value", "refresh-value")
    assert "bot-token-value" not in repr(client)


def test_a_value_moved_to_another_clients_row_does_not_open(
    store: ZaloStore, tmp_path: Path
) -> None:
    add(store, "alpine")
    add(store, "river")
    with closing(sqlite3.connect(tmp_path / "zalo.db")) as db:
        (token,) = db.execute("select bot_token from zalo_clients where name='alpine'").fetchone()
        db.execute("update zalo_clients set bot_token=? where name='river'", (token,))
        db.commit()
    with pytest.raises(DecryptionError):
        store.get_client("river")


def test_a_second_client_with_the_same_name_is_refused(store: ZaloStore) -> None:
    add(store)
    with pytest.raises(ValueError, match="already exists"):
        add(store)


def test_the_hook_token_is_checked_without_being_kept(store: ZaloStore) -> None:
    add(store)
    assert store.hook_matches("alpine", "hook-token-value")
    assert not store.hook_matches("alpine", "other")
    assert not store.hook_matches("nobody", "hook-token-value")


def test_the_same_message_id_queues_once_and_an_echo_is_a_separate_key(store: ZaloStore) -> None:
    add(store)
    event = InboundEvent(kind="text", user_id="u-1", message_id="m-1", sent_at_ms=1, text="a")
    assert store.enqueue("alpine", event)
    assert not store.enqueue("alpine", event)
    echo = InboundEvent(kind="text", user_id="u-1", message_id="m-1", sent_at_ms=1, echo=True)
    assert store.enqueue("alpine", echo)


def test_a_finished_event_leaves_the_queue_and_keeps_no_text(
    store: ZaloStore, tmp_path: Path
) -> None:
    add(store)
    store.enqueue(
        "alpine",
        InboundEvent(kind="text", user_id="u-1", message_id="m-1", sent_at_ms=1, text=SECRET_WORDS),
    )
    queued = store.next_event()
    assert queued is not None
    assert queued.event.text == SECRET_WORDS
    store.finish_event(queued.id, failed=False)
    assert store.next_event() is None
    with closing(sqlite3.connect(tmp_path / "zalo.db")) as db:
        payload = db.execute("select payload from zalo_events").fetchone()
    assert payload == ("",)


def test_an_event_that_fails_every_attempt_is_given_up_and_counted(
    store: ZaloStore, clock: Clock
) -> None:
    add(store)
    store.enqueue("alpine", InboundEvent(kind="text", user_id="u", message_id="m", sent_at_ms=1))
    for _ in range(6):
        clock.now += timedelta(hours=1)
        queued = store.next_event()
        assert queued is not None
        store.finish_event(queued.id, failed=True)
    assert store.next_event() is None
    assert store.given_up() == 1


def test_an_event_given_up_can_be_retried_and_keeps_its_text_until_then(
    store: ZaloStore, clock: Clock
) -> None:
    add(store)
    store.enqueue(
        "alpine",
        InboundEvent(kind="text", user_id="u", message_id="m", sent_at_ms=1, text=SECRET_WORDS),
    )
    for _ in range(6):
        clock.now += timedelta(hours=1)
        queued = store.next_event()
        assert queued is not None
        store.finish_event(queued.id, failed=True)
    assert store.retry_given_up() == 1
    assert store.given_up() == 0
    again = store.next_event()
    assert again is not None
    assert again.event.text == SECRET_WORDS


def test_a_delayed_event_is_not_due_until_its_time(store: ZaloStore, clock: Clock) -> None:
    add(store)
    event = InboundEvent(kind="text", user_id="u", message_id="m", sent_at_ms=1, echo=True)
    store.enqueue("alpine", event, delay=timedelta(seconds=5))
    assert store.next_event() is None
    clock.now += timedelta(seconds=6)
    assert store.next_event() is not None


def test_a_dropped_thread_is_forgotten(store: ZaloStore) -> None:
    add(store)
    store.save_thread("alpine", "u-1", 500, 40)
    store.drop_thread("alpine", "u-1")
    assert store.get_thread("alpine", "u-1") is None


def test_an_oauth_state_works_once_and_only_for_thirty_minutes(
    store: ZaloStore, clock: Clock
) -> None:
    add(store)
    store.begin_oauth("alpine", "state-1", "verifier-1")
    assert store.finish_oauth("state-1") == ("alpine", "verifier-1")
    assert store.finish_oauth("state-1") is None
    assert store.finish_oauth("never-issued") is None

    store.begin_oauth("alpine", "state-2", "verifier-2")
    clock.now += timedelta(minutes=31)
    assert store.finish_oauth("state-2") is None


def test_a_cipher_with_other_keys_cannot_read_the_clients(store: ZaloStore, tmp_path: Path) -> None:
    add(store)
    other = ZaloStore(
        create_engine(f"sqlite:///{tmp_path / 'zalo.db'}"), parse_keys(generate_key_entry("k2"))
    )
    create_schema(other._engine)
    try:
        with pytest.raises(DecryptionError):
            other.get_client("alpine")
    finally:
        other._engine.dispose()
