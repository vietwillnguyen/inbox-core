"""The report command: the numbers behind a client's daily summary and monthly report.

Source: the plan for the multi-client host's monthly report of messages, answered,
held, handed off and drafts sent as written.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine

from inbox_core.chatwoot.__main__ import main
from inbox_core.chatwoot.report import parse_moment, window_report
from inbox_core.store.sqlalchemy import SqlAlchemyConversationStore, create_schema
from tests.helpers import message

SECRET_WORDS = "my card number is 4111"


def record(at: str, decision: str, *, failures: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "at": at,
        "channel": "chatwoot",
        "thread_key": "1",
        "message_id": f"m-{at}-{decision}",
        "conversation_id": 1,
        "category": "",
        "tier": "",
        "confidence": None,
        "classifier": "",
        "decision": decision,
        "reason": "",
        "handler": "",
        "mode": "draft",
        "delivery": "none",
        "held_because": "",
        "sources": [],
        "guard": "",
        "tags": [],
        "handoff_failures": list(failures),
    }


@pytest.fixture
def client_files(tmp_path: Path) -> tuple[Path, str]:
    audit = tmp_path / "audit.jsonl"
    lines = [
        record("2026-11-30T23:59:59", "answered"),  # before the window
        record("2026-12-01T00:00:00", "answered"),
        record("2026-12-05T10:00:00", "answered"),
        record("2026-12-06T10:00:00", "answer_held"),
        record("2026-12-07T10:00:00", "handed_off"),
        record("2026-12-08T10:00:00", "handed_off", failures=("assign",)),
        record("2026-12-09T10:00:00", "duplicate"),  # not a message
        record("2026-12-31T23:59:59", "dropped"),
        record("2027-01-01T00:00:00", "answered"),  # after the window
    ]
    audit.write_text("".join(json.dumps(line) + "\n" for line in lines))
    database = f"sqlite:///{tmp_path / 'store.db'}"
    engine = create_engine(database)
    create_schema(engine)
    store = SqlAlchemyConversationStore(
        engine, clock=lambda: datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
    )
    for number in range(3):
        sent = message(SECRET_WORDS, message_id=f"in-{number}", thread=f"t-{number}")
        conversation = store.conversation_for(sent.channel, sent.thread_key, sent.sender_key)
        inbound = store.record_inbound(conversation.id, sent)
        draft = store.begin_outbound(
            conversation.id, reply_to_id=inbound.id, kind="answer", language="en", text="draft"
        )
        store.finish_outbound(draft.id, action="held", provider_ref=None, held_because="draft")
        assert store.claim_held(draft.id)
        store.resolve_review(
            draft.id,
            outcome="sent_as_written" if number < 2 else "discarded",
            reviewer="chatwoot-user:5",
        )
    engine.dispose()
    return audit, database


def utc_day(year: int, month: int, day: int) -> datetime:
    """Midnight UTC as the naive moment the store and the report use."""
    return datetime(year, month, day, tzinfo=UTC).replace(tzinfo=None)


def december() -> tuple[datetime, datetime]:
    return utc_day(2026, 12, 1), utc_day(2027, 1, 1)


def test_counts_each_outcome_in_the_window_only(client_files: tuple[Path, str]) -> None:
    audit, database = client_files
    start, end = december()
    report = window_report(audit, database, start, utc_day(2100, 1, 1))
    assert report == {
        "audit_kept": True,
        "messages": 7,  # the end is far off, so January's answer is in the window too
        "answered": 3,
        "held": 1,
        "handed_off": 2,
        "drafts_sent_as_written": 2,
    }
    december_only = window_report(audit, database, start, end)
    assert december_only["messages"] == 6
    assert december_only["answered"] == 2
    assert december_only["drafts_sent_as_written"] == 2
    november = window_report(audit, database, utc_day(2026, 11, 1), start)
    assert november["drafts_sent_as_written"] == 0


def test_the_report_holds_numbers_and_never_message_text(client_files: tuple[Path, str]) -> None:
    audit, database = client_files
    report = window_report(audit, database, *december())
    assert SECRET_WORDS not in json.dumps(report)
    assert all(isinstance(value, (int, bool)) for value in report.values())


def test_a_service_with_no_audit_file_says_so(tmp_path: Path) -> None:
    database = f"sqlite:///{tmp_path / 'store.db'}"
    report = window_report(tmp_path / "missing.jsonl", database, *december())
    assert report["audit_kept"] is False
    assert report["messages"] == 0


def test_a_moment_with_an_offset_becomes_naive_utc() -> None:
    assert parse_moment("2026-12-01T00:00:00Z") == utc_day(2026, 12, 1)
    assert parse_moment("2026-12-01T09:00:00+09:00") == utc_day(2026, 12, 1)
    assert parse_moment("2026-12-01") == utc_day(2026, 12, 1)


def test_the_command_prints_the_json_and_refuses_bad_input(
    client_files: tuple[Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    audit, database = client_files
    monkeypatch.setenv("INBOX_CORE_AUDIT_PATH", str(audit))
    monkeypatch.setenv("INBOX_CORE_DATABASE_URL", database)
    assert (
        main(["report", "--since", "2026-12-01T00:00:00Z", "--until", "2027-01-01T00:00:00Z"]) == 0
    )
    assert json.loads(capsys.readouterr().out)["answered"] == 2
    with pytest.raises(SystemExit):
        main(["report", "--since", "yesterday", "--until", "2027-01-01"])
    monkeypatch.delenv("INBOX_CORE_AUDIT_PATH")
    with pytest.raises(SystemExit):
        main(["report", "--since", "2026-12-01", "--until", "2027-01-01"])


def test_the_hosts_own_check_messages_are_not_counted(
    client_files: tuple[Path, str], tmp_path: Path
) -> None:
    """Source: the report's figures are real messages, not the daily check's own questions."""
    _, database = client_files
    audit = tmp_path / "with-checks.jsonl"
    check = {**record("2026-12-05T10:00:00", "answered"), "message_id": "check-1", "check": True}
    lines = [
        record("2026-12-05T09:00:00", "answered"),
        check,
        check,
        record("2026-12-05T11:00:00", "handed_off"),
    ]
    audit.write_text("".join(json.dumps(line) + "\n" for line in lines))
    start, end = december()
    report = window_report(audit, database, start, end)
    assert (report["messages"], report["answered"], report["handed_off"]) == (2, 1, 1)
