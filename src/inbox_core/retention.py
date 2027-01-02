"""Retention: delete stored content older than N days, keep the record of what happened.

The store deletes content when asked; this module is the asking. One run:

1. expires every held draft older than the cutoff, so nobody can send a
   reply to a message whose text is about to be deleted, and so it is counted
   as ``expired`` in the acceptance rate; then
2. erases the encrypted content of every message older than the cutoff,
   keeping its row, because dedupe, the send caps and the metrics read it.

The audit file (:class:`inbox_core.pipeline.JsonlAuditSink`) holds no content,
but it names conversations and messages, so :func:`trim_audit` removes its
records older than a period of their own, :data:`AUDIT_DAYS` unless the client
sets one. That period is longer than a conversation's because the reports and
the console's figures are counted from these records, and never shorter than
:data:`MIN_AUDIT_DAYS`, so last month's report always has its records.

Call :func:`run_retention` from your scheduler, or run it as a command
against a SQL store (needs ``inbox-core[sqlalchemy]``)::

    python -m inbox_core.retention --database-url sqlite:///inbox.db --days 30

It prints a JSON report of numbers only. Erasing needs no encryption key.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import tempfile
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from inbox_core.store import ConversationStore, as_naive_utc

__all__ = [
    "AUDIT_DAYS",
    "MIN_AUDIT_DAYS",
    "RETENTION_REVIEWER",
    "AuditTrimReport",
    "RetentionReport",
    "audit_file_lock",
    "main",
    "run_retention",
    "trim_audit",
]

logger = logging.getLogger("inbox_core.retention")

RETENTION_REVIEWER = "retention"
"""The reviewer recorded on drafts that retention expired."""

AUDIT_DAYS = 400
"""Days audit records are kept when the client sets no period: a year of reports, and a margin."""

MIN_AUDIT_DAYS = 62
"""The shortest audit period: a month's report, run early the next month, reads the whole month."""


@dataclass(frozen=True)
class RetentionReport:
    """What one retention run did. ``cutoff`` is naive UTC in ISO format."""

    cutoff: str
    drafts_expired: int
    messages_erased: int

    def to_dict(self) -> dict[str, object]:
        """A JSON-ready dictionary."""
        return asdict(self)


def run_retention(
    store: ConversationStore,
    *,
    days: int,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> RetentionReport:
    """Expire drafts and erase content older than ``days`` days."""
    if isinstance(days, bool) or not isinstance(days, int) or days < 1:
        raise ValueError("days must be a whole number of at least 1")
    cutoff = as_naive_utc(clock()) - timedelta(days=days)
    expired = store.expire_held(cutoff, reviewer=RETENTION_REVIEWER)
    erased = store.erase_content_before(cutoff)
    logger.info("retention before %s: %d drafts expired, %d erased", cutoff, expired, erased)
    return RetentionReport(cutoff.isoformat(), expired, erased)


@dataclass(frozen=True)
class AuditTrimReport:
    """What one trim of the audit file kept and removed. ``cutoff`` is naive UTC in ISO format."""

    cutoff: str
    records_kept: int
    records_removed: int

    def to_dict(self) -> dict[str, object]:
        """A JSON-ready dictionary."""
        return asdict(self)


@contextmanager
def audit_file_lock(path: Path) -> Iterator[None]:
    """Hold the audit file's lock: appends and :func:`trim_audit` exclude each other.

    The lock is a file beside the audit file, not the audit file itself, because
    trimming replaces the audit file by renaming a new one over it, and a lock
    on the old file would not stop an append to the new one. The service and the
    retention job run in different containers over the same data volume, so the
    lock is ``flock``, which the kernel holds across them. Where there is no
    ``fcntl`` (Windows) nothing is locked.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import fcntl
    except ImportError:  # pragma: no cover - not on the platforms this is deployed to
        yield
        return
    with path.with_name(path.name + ".lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _written_at(line: str) -> datetime | None:
    """When an audit line was written, or None for a line that is not a dated record."""
    try:
        data = json.loads(line)
        at = datetime.fromisoformat(data["at"]) if isinstance(data, dict) else None
    except (ValueError, KeyError, TypeError):
        return None
    return None if at is None else as_naive_utc(at)


def trim_audit(
    path: str | Path,
    *,
    days: int = AUDIT_DAYS,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> AuditTrimReport:
    """Remove the audit file's records older than ``days`` days, keeping the rest in order.

    The kept lines go to a new file beside it, with the old one's permissions,
    which is renamed over the old one under :func:`audit_file_lock`, so a
    reader sees the whole old file or the whole new one and no append is lost.
    A line that is not a record with a readable ``at`` is removed too: no
    reader can use it.
    """
    if isinstance(days, bool) or not isinstance(days, int) or days < MIN_AUDIT_DAYS:
        raise ValueError(f"audit days must be a whole number of at least {MIN_AUDIT_DAYS}")
    cutoff = as_naive_utc(clock()) - timedelta(days=days)
    audit = Path(path)
    kept = removed = 0
    with audit_file_lock(audit):
        if not audit.exists():
            return AuditTrimReport(cutoff.isoformat(), 0, 0)
        handle, staging = tempfile.mkstemp(dir=audit.parent, prefix=f".{audit.name}.")
        try:
            with open(handle, "w", encoding="utf-8") as out, audit.open(encoding="utf-8") as source:
                for line in source:
                    at = _written_at(line)
                    if at is None or at < cutoff:
                        removed += 1
                        continue
                    out.write(line if line.endswith("\n") else line + "\n")
                    kept += 1
            if removed:
                os.chmod(staging, audit.stat().st_mode & 0o777)
                os.replace(staging, audit)
        finally:
            if os.path.exists(staging):
                os.unlink(staging)
    logger.info("audit trim before %s: %d kept, %d removed", cutoff, kept, removed)
    return AuditTrimReport(cutoff.isoformat(), kept, removed)


def _positive(value: str) -> int:
    try:
        days = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("days must be a whole number") from None
    if days < 1:
        raise argparse.ArgumentTypeError("days must be at least 1")
    return days


def main(argv: Sequence[str] | None = None) -> int:
    """Run retention once against a SQL store and print the report."""
    parser = argparse.ArgumentParser(
        prog="python -m inbox_core.retention",
        description="Delete stored message content older than N days, keeping the skeleton.",
    )
    parser.add_argument("--database-url", required=True, help="a SQLAlchemy database URL")
    parser.add_argument("--days", required=True, type=_positive, help="keep this many days")
    args = parser.parse_args(argv)

    from sqlalchemy import create_engine

    from inbox_core.store.sqlalchemy import SqlAlchemyConversationStore, create_schema

    engine = create_engine(args.database_url)
    try:
        create_schema(engine)
        report = run_retention(SqlAlchemyConversationStore(engine), days=args.days)
    finally:
        engine.dispose()
    print(json.dumps(report.to_dict(), sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised through main()
    raise SystemExit(main())
