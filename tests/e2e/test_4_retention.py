"""The retention job against the running stack: old transcripts go, recent ones stay.

Audit records have a period of their own, longer than the transcripts'.
"""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest

from tests.e2e.stack import Agent, Visitor, audit_for, compose, rails, stack, until

MODE = "auto"
pytestmark = pytest.mark.usefixtures("mode")


# Run inside the service container; the thread key is a bound parameter.
BACKDATE = """
import sqlite3, sys
db = sqlite3.connect("/data/inbox-core.db")
db.execute(
    "update inbox_messages set created_at = datetime('now', '-40 days') where conversation_id ="
    " (select id from inbox_conversations where channel = 'chatwoot' and thread_key = ?)",
    (sys.argv[1],),
)
db.commit()
"""
CONTENT = """
import json, sqlite3, sys
db = sqlite3.connect("/data/inbox-core.db")
rows = db.execute(
    "select body_encrypted is not null from inbox_messages where conversation_id ="
    " (select id from inbox_conversations where channel = 'chatwoot' and thread_key = ?)",
    (sys.argv[1],),
)
print(json.dumps([r[0] for r in rows]))
"""


# Moves one conversation's audit records back by argv[2] days, under the lock the
# service appends with, so a record written meanwhile is not lost.
BACKDATE_AUDIT = """
import json, os, sys
from datetime import datetime, timedelta
from pathlib import Path
from inbox_core.retention import audit_file_lock
path = Path(os.environ["INBOX_CORE_AUDIT_PATH"])
with audit_file_lock(path):
    lines = []
    for line in path.read_text().splitlines():
        record = json.loads(line)
        if record["thread_key"] == sys.argv[1]:
            at = datetime.fromisoformat(record["at"]) - timedelta(days=int(sys.argv[2]))
            record["at"] = at.isoformat()
        lines.append(json.dumps(record, sort_keys=True))
    path.write_text("".join(line + "\\n" for line in lines))
"""


def in_service(script: str, thread_key: str, *args: str) -> str:
    python = "/app/.venv/bin/python"
    return compose("exec", "-T", "inbox-core", python, "-c", script, thread_key, *args)


def backdate_core(thread_key: str) -> None:
    in_service(BACKDATE, thread_key)


def core_content(thread_key: str) -> list[int]:
    found: list[int] = json.loads(in_service(CONTENT, thread_key))
    return found


def test_old_transcripts_are_deleted_in_chatwoot_and_erased_in_the_core(
    visitor: Callable[[], Visitor], admin: Agent
) -> None:
    old, recent = visitor(), visitor()
    old.say("What are your opening hours?")
    recent.say("Where is the library?")
    until(old.replies, timeout=30)
    until(recent.replies, timeout=30)
    old_id, recent_id = old.conversation_id or 0, recent.conversation_id or 0
    contact = admin.conversation(old_id)["meta"]["sender"]["id"]
    rails(
        f"Conversation.find_by!(display_id: {old_id}).update_columns(last_activity_at: 40.days.ago)"
    )
    backdate_core(str(old_id))

    report = json.loads(stack("retention", "30"))
    assert report["chatwoot"]["conversations_deleted"] >= 1
    assert report["chatwoot"]["failures"] == 0
    assert report["core"]["messages_erased"] >= 2

    until(lambda: admin.call("GET", f"/conversations/{old_id}").status_code == 404, timeout=60)
    assert admin.call("GET", f"/conversations/{recent_id}").status_code == 200
    until(lambda: admin.call("GET", f"/contacts/{contact}").status_code == 404, timeout=60)
    # The core keeps the skeleton (dedupe and metrics read it) but not the text.
    erased = core_content(str(old_id))
    assert erased
    assert not any(erased)
    assert all(core_content(str(recent_id)))


def test_audit_records_are_kept_for_their_own_period(visitor: Callable[[], Visitor]) -> None:
    # Intent: the privacy review's gap list, which found audit records never trimmed.
    old, kept = visitor(), visitor()
    old.say("What are your opening hours?")
    kept.say("Where is the library?")
    until(lambda: audit_for(old.conversation_id or 0), timeout=30)
    until(lambda: audit_for(kept.conversation_id or 0), timeout=30)
    # Past the 90-day audit period, and inside it while older than the 30 days
    # the transcripts are kept.
    in_service(BACKDATE_AUDIT, str(old.conversation_id), "100")
    in_service(BACKDATE_AUDIT, str(kept.conversation_id), "50")

    report = json.loads(stack("retention", "30", "90"))

    assert report["audit"]["records_removed"] >= 1
    assert audit_for(old.conversation_id or 0) == []
    assert audit_for(kept.conversation_id or 0)
