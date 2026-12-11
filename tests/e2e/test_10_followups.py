"""After a hand-off, in the real local stack: "are you a bot?", silence, and auto-resolve.

The Instagram conversation that prompted these (see
``tests/chatwoot/test_followups.py``) is replayed there, over a fake Chatwoot,
with the 18 hours it took. Here the same paths run through Chatwoot v4.20.3's
own code in the website widget: the identity answer, a hand-off nobody
answered (its pause moved back 13 hours in the service's store, as the
retention test moves old transcripts), and Chatwoot's own auto-resolve job
followed by the visitor writing again.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest

from tests.e2e.stack import Agent, Visitor, audit_for, compose, quiet_for, rails, until

MODE = "auto"
pytestmark = pytest.mark.usefixtures("mode")

DAMAGE = "The drill I borrowed stopped working and the battery was burning hot."
STILL_BROKEN = "The drill is still broken, what should I do with it?"
QUESTION = "What are your opening hours?"
HOURS = "Wednesdays from 5pm to 8pm"
HOLDING = "Thanks for writing to the Brambleford Tool Library."
STILL_WAITING = "We have not forgotten you."

# Run inside the service container; the thread key is a bound parameter.
BACKDATE_PAUSE = """
import sqlite3, sys
db = sqlite3.connect("/data/inbox-core.db")
changed = db.execute(
    "update inbox_conversations set updated_at = datetime(updated_at, '-13 hours')"
    " where channel = 'chatwoot' and thread_key = ? and status = 'paused_handoff'",
    (sys.argv[1],),
).rowcount
db.commit()
print(changed)
"""


def backdate_pause(thread_key: str) -> None:
    """Make the hand-off 13 hours old, as if nobody had answered it since."""
    python = "/app/.venv/bin/python"
    changed = compose("exec", "-T", "inbox-core", python, "-c", BACKDATE_PAUSE, thread_key)
    assert changed.strip() == "1"


def decisions(conversation_id: int) -> list[str]:
    return [str(r["decision"]) for r in audit_for(conversation_id)]


def handed_off(person: Visitor, admin: Agent) -> int:
    person.say(DAMAGE)
    (holding,) = until(person.replies, timeout=30)
    assert holding.startswith(HOLDING)
    conversation_id = person.conversation_id or 0
    until(lambda: admin.conversation(conversation_id)["status"] == "open", timeout=20)
    until(lambda: "handed_off" in decisions(conversation_id), timeout=10)
    return conversation_id


def test_are_you_a_bot_is_answered_honestly_and_the_bot_keeps_the_conversation(
    visitor: Callable[[], Visitor], admin: Agent
) -> None:
    person = visitor()
    person.say("Are you a bot?")
    (answer,) = until(person.replies, timeout=30)
    assert "automated assistant for Brambleford Tool Library" in answer
    assert "a person from the team can take over" in answer
    conversation_id = person.conversation_id or 0
    record = until(
        lambda: [r for r in audit_for(conversation_id) if r["decision"] == "answered"], timeout=10
    )[-1]
    assert (record["decision"], record["handler"], record["tags"]) == (
        "answered",
        "identity",
        ["identity:en"],
    )
    found = admin.conversation(conversation_id)
    assert found["status"] == "pending"
    assert "handoff" not in found["labels"]
    # And in Vietnamese, in the same conversation.
    person.say("bạn là AI à?")
    until(lambda: len(person.replies()) == 2, timeout=30)
    assert "trợ lý tự động của Brambleford Tool Library" in person.replies()[-1]


def test_a_hand_off_nobody_answers_is_stepped_back_into_once(
    visitor: Callable[[], Visitor], admin: Agent
) -> None:
    person = visitor()
    conversation_id = handed_off(person, admin)
    person.say("hello?")
    quiet_for(lambda: len(person.replies()) > 1, 6)
    assert decisions(conversation_id)[-1] == "left_for_person"

    backdate_pause(str(conversation_id))
    person.say(STILL_BROKEN)
    until(lambda: len(person.replies()) == 2, timeout=30)
    assert person.replies()[-1].startswith(STILL_WAITING)
    record = until(
        lambda: [r for r in audit_for(conversation_id) if "reengaged" in r["tags"]], timeout=10
    )[-1]
    assert record["decision"] == "handed_off"
    assert record["reason"].startswith("nobody replied within 12 hours of the hand-off")
    notes = [m["content"] for m in admin.messages(conversation_id) if m["private"]]
    assert any("stepped back in" in note for note in notes)
    assert STILL_BROKEN not in "".join(notes)

    # The step-in was a new hand-off: the next message waits for a person again.
    person.say("anyone?")
    quiet_for(lambda: len(person.replies()) > 2, 6)
    assert decisions(conversation_id)[-1] == "left_for_person"


def test_after_the_quiet_period_a_question_is_answered_and_the_hand_off_stays(
    visitor: Callable[[], Visitor], admin: Agent
) -> None:
    person = visitor()
    conversation_id = handed_off(person, admin)
    backdate_pause(str(conversation_id))
    person.say(QUESTION)
    until(lambda: len(person.replies()) == 2, timeout=30)
    assert HOURS in person.replies()[-1]
    # The widget can show the answer before the audit record is written.
    record = until(
        lambda: [r for r in audit_for(conversation_id) if "reengaged" in r["tags"]], timeout=10
    )[-1]
    assert record["decision"] == "answered"
    # Still handed off, so the next question is stepped into the same way.
    person.say(QUESTION)
    until(lambda: len(person.replies()) == 3, timeout=30)
    assert HOURS in person.replies()[-1]
    stepped_in = until(
        lambda: [r for r in audit_for(conversation_id) if "reengaged" in r["tags"]][1:],
        timeout=10,
    )
    assert [r["decision"] for r in stepped_in] == ["answered"]


@pytest.fixture
def auto_resolve(account: int) -> Iterator[None]:
    """Turn on the account's auto-resolve, as the live demo has it, and off again."""
    rails(f"Account.find({account}).update!(auto_resolve_after: 10)")
    yield
    rails(f"a = Account.find({account}); a.auto_resolve_after = nil; a.save!(validate: false)")


def test_a_conversation_chatwoot_auto_resolved_reopens_for_the_bot(
    visitor: Callable[[], Visitor], admin: Agent, account: int, auto_resolve: None
) -> None:
    person = visitor()
    conversation_id = handed_off(person, admin)
    # Chatwoot's own job, as its scheduler runs it, once the conversation has
    # been idle for longer than auto_resolve_after.
    rails(
        f"c = Conversation.find_by!(account_id: {account}, display_id: {conversation_id}); "
        "c.update_columns(last_activity_at: 1.day.ago); "
        f"Conversations::ResolutionJob.perform_now(account: Account.find({account}))"
    )
    until(lambda: admin.conversation(conversation_id)["status"] == "resolved", timeout=20)

    person.say(QUESTION)

    def reopened() -> dict[str, Any] | None:
        found = admin.conversation(conversation_id)
        return found if found["status"] == "pending" else None

    until(reopened, timeout=20)
    until(lambda: len(person.replies()) == 2, timeout=30)
    assert HOURS in person.replies()[-1]
    until(lambda: decisions(conversation_id)[-1] == "answered", timeout=10)
    # Given back to the bot by the resolution, not stepped back into.
    assert all("reengaged" not in r["tags"] for r in audit_for(conversation_id))
