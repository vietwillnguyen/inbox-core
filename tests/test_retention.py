"""Retention: content older than N days is deleted, the skeleton is kept."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from inbox_core.pipeline import JsonlAuditSink
from inbox_core.retention import (
    AuditTrimReport,
    RetentionReport,
    audit_file_lock,
    main,
    run_retention,
    trim_audit,
)
from tests.helpers import message
from tests.test_pipeline import QUESTION, harness
from tests.test_review import Clock, make_store

NOW = datetime(2026, 5, 1, 9, 0, tzinfo=UTC)


@pytest.fixture(params=["memory", "sqlalchemy"])
def store_kind(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def two_ages(store_kind: str, tmp_path: Path, *, mode: str = "auto") -> tuple[Any, Clock]:
    clock = Clock()
    store = make_store(store_kind, tmp_path, clock)
    h = harness(mode=mode, store=store, clock=clock)
    h.pipeline.process(message(QUESTION, message_id="old", thread="t-old"))
    clock.now = NOW + timedelta(days=40)
    h.pipeline.process(message(QUESTION, message_id="new", thread="t-new"))
    return h, clock


class TestTheStore:
    def test_erasing_before_a_cutoff_keeps_newer_content_and_every_row(
        self, store_kind: str, tmp_path: Path
    ) -> None:
        h, _ = two_ages(store_kind, tmp_path)
        before = len(h.store.messages_in(1)) + len(h.store.messages_in(2))
        erased = h.store.erase_content_before(NOW + timedelta(days=10))
        assert erased == 2  # the old inbound message and its answer
        assert all(not m.has_content for m in h.store.messages_in(1))
        assert all(m.content_erased_at is not None for m in h.store.messages_in(1))
        assert all(m.has_content for m in h.store.messages_in(2))
        assert len(h.store.messages_in(1)) + len(h.store.messages_in(2)) == before
        # Dedupe still reads the skeleton.
        assert h.store.is_handled("web", "old")
        assert h.store.erase_content_before(NOW + timedelta(days=10)) == 0

    def test_an_aware_cutoff_is_compared_in_utc(self, store_kind: str, tmp_path: Path) -> None:
        h, _ = two_ages(store_kind, tmp_path)
        from zoneinfo import ZoneInfo

        aware = (NOW + timedelta(days=10)).astimezone(ZoneInfo("Asia/Ho_Chi_Minh"))
        assert h.store.erase_content_before(aware) == 2


class TestTheJob:
    def test_it_expires_old_drafts_then_erases_old_content(
        self, store_kind: str, tmp_path: Path
    ) -> None:
        h, clock = two_ages(store_kind, tmp_path, mode="draft")
        report = run_retention(h.store, days=30, clock=clock)
        assert report == RetentionReport(
            cutoff=(NOW + timedelta(days=10)).replace(tzinfo=None).isoformat(),
            drafts_expired=1,
            messages_erased=2,
        )
        old_draft = h.store.messages_in(1)[-1]
        assert (old_draft.action, old_draft.review_outcome) == ("expired", "expired")
        assert old_draft.reviewed_by == "retention"
        assert len(h.pipeline.drafts.pending(2)) == 1

    def test_days_must_be_positive(self, store_kind: str, tmp_path: Path) -> None:
        h, clock = two_ages(store_kind, tmp_path)
        with pytest.raises(ValueError, match="days"):
            run_retention(h.store, days=0, clock=clock)

    def test_the_report_is_numbers_only(self) -> None:
        report = RetentionReport(cutoff="2026-01-01T00:00:00", drafts_expired=1, messages_erased=2)
        assert report.to_dict() == {
            "cutoff": "2026-01-01T00:00:00",
            "drafts_expired": 1,
            "messages_erased": 2,
        }


def audit_of_two_ages(tmp_path: Path) -> tuple[Path, Clock]:
    """An audit file of the service's own records: one written 500 days ago, one now."""
    path = tmp_path / "audit" / "audit.jsonl"
    clock = Clock()
    h = harness(clock=clock)
    sink = JsonlAuditSink(path)
    sink.emit(h.pipeline.process(message(QUESTION, message_id="old", thread="t-old")))
    clock.now = NOW + timedelta(days=500)
    sink.emit(h.pipeline.process(message(QUESTION, message_id="new", thread="t-new")))
    return path, clock


def message_ids(path: Path) -> list[str]:
    return [json.loads(line)["message_id"] for line in path.read_text().splitlines()]


class TestTheAuditFile:
    """Intent: the privacy review's gap list, which found audit records never trimmed."""

    def test_records_older_than_the_period_go_and_newer_ones_stay(self, tmp_path: Path) -> None:
        path, clock = audit_of_two_ages(tmp_path)
        report = trim_audit(path, days=400, clock=clock)
        assert report == AuditTrimReport(
            cutoff=(NOW + timedelta(days=100)).replace(tzinfo=None).isoformat(),
            records_kept=1,
            records_removed=1,
        )
        assert message_ids(path) == ["new"]
        assert trim_audit(path, days=400, clock=clock).records_removed == 0

    def test_the_default_period_is_400_days(self, tmp_path: Path) -> None:
        path, clock = audit_of_two_ages(tmp_path)
        clock.now = NOW + timedelta(days=399)
        assert trim_audit(path, clock=clock).records_removed == 0
        clock.now = NOW + timedelta(days=401)
        assert trim_audit(path, clock=clock).records_removed == 1

    def test_a_line_that_is_not_a_dated_record_goes_too(self, tmp_path: Path) -> None:
        path, clock = audit_of_two_ages(tmp_path)
        with path.open("a") as handle:
            handle.write('{"decision": "answered"}\n{"at": "yesterday"}\n{"at": "2026-05')
        assert trim_audit(path, days=400, clock=clock).records_removed == 4
        assert message_ids(path) == ["new"]

    def test_a_missing_file_is_left_missing(self, tmp_path: Path) -> None:
        path = tmp_path / "audit" / "audit.jsonl"
        assert trim_audit(path, days=400).records_kept == 0
        assert not path.exists()

    def test_the_file_keeps_its_permissions(self, tmp_path: Path) -> None:
        path, clock = audit_of_two_ages(tmp_path)
        path.chmod(0o640)
        trim_audit(path, days=400, clock=clock)
        assert path.stat().st_mode & 0o777 == 0o640

    @pytest.mark.parametrize("days", [0, 61, True])
    def test_a_period_shorter_than_two_months_is_refused(self, tmp_path: Path, days: int) -> None:
        with pytest.raises(ValueError, match="at least 62"):
            trim_audit(tmp_path / "audit.jsonl", days=days)

    def test_the_trim_holds_the_lock_while_it_reads(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # An append between the trim's read and its rename would be lost, so the
        # sink and the trim take the same lock; this probes it mid-trim.
        from inbox_core import retention

        path, clock = audit_of_two_ages(tmp_path)
        real = retention._written_at
        probes: list[bool] = []

        def probing(line: str) -> object:
            probes.append(is_locked(path))
            return real(line)

        monkeypatch.setattr(retention, "_written_at", probing)
        trim_audit(path, days=400, clock=clock)
        assert probes == [True, True]
        assert not is_locked(path)

    def test_the_sink_holds_the_same_lock_while_it_appends(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path, _ = audit_of_two_ages(tmp_path)
        real_open = Path.open
        probes: list[bool] = []

        def probing(self: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
            if self == path and mode == "a":
                probes.append(is_locked(path))
            return real_open(self, mode, *args, **kwargs)

        monkeypatch.setattr(Path, "open", probing)
        JsonlAuditSink(path).emit(harness().pipeline.process(message(QUESTION)))
        assert probes == [True]

    def test_while_the_lock_is_held_it_is_held(self, tmp_path: Path) -> None:
        path = tmp_path / "audit.jsonl"
        with audit_file_lock(path):
            assert is_locked(path)
        assert not is_locked(path)


def is_locked(path: Path) -> bool:
    """Whether another holder has the audit file's lock, asked without waiting."""
    import fcntl

    with path.with_name(path.name + ".lock").open("a") as probe:
        try:
            fcntl.flock(probe.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(probe.fileno(), fcntl.LOCK_UN)
        return False


class TestTheCommand:
    def test_it_runs_against_a_database(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        two_ages("sqlalchemy", tmp_path)
        url = f"sqlite:///{tmp_path / 'review.db'}"
        assert main(["--database-url", url, "--days", "1"]) == 0
        printed = json.loads(capsys.readouterr().out)
        assert printed["messages_erased"] == 4
        assert printed["drafts_expired"] == 0

    @pytest.mark.parametrize("days", ["0", "thirty"])
    def test_it_refuses_a_bad_day_count(
        self, days: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit):
            main(["--database-url", "sqlite://", "--days", days])
        assert "days" in capsys.readouterr().err
