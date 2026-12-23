"""The counts behind a client's daily summary and monthly report.

``python -m inbox_core.chatwoot report --since T --until T`` prints one JSON
object of numbers for the half-open window ``[since, until)`` (UTC): messages,
answered, held, handed off, and the drafts a person sent exactly as written.
It reads the audit file and the store's review outcomes only, so it carries no
message text, and the host turns the numbers into fixed phrases.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine

from inbox_core.chatwoot.console import figures_between, jsonl_audit_reader
from inbox_core.store.sqlalchemy import SqlAlchemyConversationStore, create_schema

__all__ = ["parse_moment", "window_report"]


def parse_moment(text: str) -> datetime:
    """An ISO 8601 moment as naive UTC; a moment with an offset is converted."""
    moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


def window_report(
    audit_path: Path, database_url: str, start: datetime, end: datetime
) -> dict[str, Any]:
    """Counts for ``[start, end)``; ``audit_kept`` is false when no audit file exists yet."""
    records = (
        jsonl_audit_reader(audit_path, limit=os.path.getsize(audit_path) + 1)()
        if (audit_path.exists())
        else None
    )
    figures = figures_between(records or [], start, end, real_only=True)
    engine = create_engine(database_url)
    try:
        create_schema(engine)
        reviewed = SqlAlchemyConversationStore(engine).review_outcomes_between(start, end)
    finally:
        engine.dispose()
    return {
        "audit_kept": records is not None,
        "messages": figures.messages,
        "answered": figures.answered,
        "held": figures.held,
        "handed_off": figures.handed_off,
        "drafts_sent_as_written": reviewed.get("sent_as_written", 0),
    }
