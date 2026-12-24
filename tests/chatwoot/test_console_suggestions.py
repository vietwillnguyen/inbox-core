"""The console's suggested answers, approved answers and Overview figures, over the real service.

Intent: INC-134's layout A, built by its console part - an administrator sees waiting
suggestions most asked first, approves (into the service's approved answers), tries, edits and
rejects them, and reads seven-day figures on the Overview, the last of them the sent replies
that cited an approved answer; nobody else may; no response holds the visitor's own message.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.chatwoot.conftest import Stack, build_stack, message_payload, resolved_payload
from tests.chatwoot.fake import ADMIN_TOKEN, AGENT_TOKEN, OTHER_AGENT_TOKEN
from tests.chatwoot.test_gap_suggestions_e2e import ASKED, listed, posted
from tests.chatwoot.test_tab import bearer, session_of
from tests.suggestions.support import REPLY, FakeSuggester, draft_of

CARGO_ANSWER = FakeSuggester().draft.answer


def made(stack: Stack, suggester: FakeSuggester, conversation: int, **draft: Any) -> None:
    """A visitor asks, a person answers, the conversation resolves: one suggestion is written."""
    suggester.draft = draft_of(**draft)
    stack.chatwoot.conversation(conversation, contact_name="Visitor Example")
    base = conversation * 100
    stack.visitor_says(conversation, base, ASKED)
    stack.chatwoot.message(base + 1, conversation, REPLY, message_type=1, sender_type="User")
    stack.webhook(
        message_payload(conversation, base + 1, REPLY, message_type="outgoing", sender_type="user")
    )
    stack.chatwoot.conversations[conversation]["status"] = "resolved"
    assert stack.webhook(resolved_payload(conversation)).status_code == 200


@pytest.fixture
def pair(tmp_path: Path) -> Any:
    """Two waiting suggestions: the one made first was asked twice, the newer one once."""
    suggester = FakeSuggester()
    stack = build_stack(tmp_path, history_token=AGENT_TOKEN, suggester=suggester)
    made(stack, suggester, 20)
    made(stack, suggester, 21)  # the same question again: joins the first, asked twice
    made(
        stack,
        suggester,
        22,
        title="Is there a deposit for a cargo bike?",
        keywords=("deposit", "bond"),
        answer="Yes, a deposit of 40 dollars is kept until the bike comes back.",
    )
    yield stack
    stack.parts.store.close()


def overview(stack: Stack, token: str = ADMIN_TOKEN) -> Any:
    return stack.client.get("/tab/assistant/overview", headers=bearer(session_of(stack, token)))


def test_waiting_suggestions_come_most_asked_first(pair: Any) -> None:
    stack = pair
    body = listed(stack, query="?status=waiting").json()
    assert [(s["asked"], s["title"]) for s in body["suggestions"]] == [
        (2, "Do you rent out cargo bikes?"),
        (1, "Is there a deposit for a cargo bike?"),
    ]


def test_the_overview_counts_found_closed_and_waiting(pair: Any) -> None:
    stack = pair
    session = session_of(stack, ADMIN_TOKEN)
    assert posted(stack, "/tab/assistant/suggestions/1/approve", session).status_code == 200
    gaps = overview(stack).json()["gaps"]
    # Two suggestions written and one repeat joined; one approved; one still waiting.
    assert gaps == {"found": 3, "closed": 1, "waiting": 1, "used": 0}


def test_suggestions_older_than_seven_days_are_not_in_the_figures(pair: Any) -> None:
    stack = pair
    session = session_of(stack, ADMIN_TOKEN)
    assert posted(stack, "/tab/assistant/suggestions/1/approve", session).status_code == 200
    stack.clock.offset += timedelta(days=8).total_seconds()
    gaps = overview(stack).json()["gaps"]
    assert (gaps["found"], gaps["closed"], gaps["waiting"]) == (0, 0, 1)


def test_used_in_replies_counts_this_weeks_sent_replies_that_cited_an_approved_answer(
    pair: Any,
) -> None:
    stack = pair
    session = session_of(stack, ADMIN_TOKEN)
    assert posted(stack, "/tab/assistant/suggestions/1/approve", session).status_code == 200
    # Another visitor, so the earlier visitor's per-sender cap does not hold the reply.
    stack.chatwoot.conversation(30, contact=51)
    stack.visitor_says(30, 3000, "Do you rent out cargo bikes for a weekend?")
    assert stack.chatwoot.public_messages(30) == [CARGO_ANSWER]
    assert overview(stack).json()["gaps"]["used"] == 1

    stack.clock.offset += timedelta(days=8).total_seconds()
    assert overview(stack).json()["gaps"]["used"] == 0


def test_removing_an_answer_keeps_the_replies_it_already_served_counted(pair: Any) -> None:
    # The captain's ruling on review: a count of replies already sent does not shrink when an
    # administrator removes the answer, and a restored answer keeps its count.
    stack = pair
    session = session_of(stack, ADMIN_TOKEN)
    assert posted(stack, "/tab/assistant/suggestions/1/approve", session).status_code == 200
    stack.chatwoot.conversation(30, contact=51)
    stack.visitor_says(30, 3000, "Do you rent out cargo bikes for a weekend?")
    assert stack.chatwoot.public_messages(30) == [CARGO_ANSWER]

    assert posted(stack, "/tab/assistant/answers/approved-1/remove", session).status_code == 200
    assert overview(stack).json()["gaps"]["used"] == 1

    assert posted(stack, "/tab/assistant/answers/versions/1/restore", session).status_code == 200
    kept = stack.client.get("/tab/assistant/answers", headers=bearer(session)).json()
    assert [(a["id"], a["cited"]) for a in kept["answers"]] == [("approved-1", 1)]


def test_a_client_with_suggestions_off_has_no_figures_to_show(tmp_path: Path) -> None:
    stack = build_stack(tmp_path)
    try:
        assert overview(stack).json().get("gaps") is None
        assert listed(stack).json()["written"] is False
    finally:
        stack.parts.store.close()


def test_approving_saves_the_answer_and_closes_the_suggestion(pair: Any) -> None:
    stack = pair
    session = session_of(stack, ADMIN_TOKEN)
    done = posted(stack, "/tab/assistant/suggestions/1/approve", session)
    assert (done.status_code, done.json()["status"]) == (200, "approved")
    kept = stack.client.get("/tab/assistant/answers", headers=bearer(session)).json()
    assert [a["title"] for a in kept["answers"]] == ["Do you rent out cargo bikes?"]
    assert listed(stack).json()["can_approve"] is True


def test_only_an_administrator_reads_the_figures(pair: Any) -> None:
    stack = pair
    assert overview(stack, OTHER_AGENT_TOKEN).status_code == 403


def test_no_response_holds_the_visitors_own_words(pair: Any) -> None:
    stack = pair
    session = session_of(stack, ADMIN_TOKEN)
    posted(stack, "/tab/assistant/suggestions/1/approve", session)
    seen = [
        listed(stack).text,
        overview(stack).text,
        posted(stack, "/tab/assistant/suggestions/3/try", session).text,
    ]
    for text in seen:
        assert ASKED not in text
