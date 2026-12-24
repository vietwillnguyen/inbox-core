"""The console's suggested answers, approved answers and Overview figures, over the real service.

Intent: INC-134's layout A, built by its console part - an administrator sees waiting
suggestions most asked first, approves (once approved answers have a home), tries, edits and
rejects them, removes an approved answer, and reads four seven-day figures on the Overview;
nobody else may; no response holds the visitor's own message. A stand-in home stands for
the storage that another change builds.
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
from tests.suggestions.support import REPLY, FakeAnswerBook, FakeSuggester, draft_of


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
    book = FakeAnswerBook()
    stack = build_stack(tmp_path, history_token=AGENT_TOKEN, suggester=suggester, answer_home=book)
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
    yield stack, book
    stack.parts.store.close()


def overview(stack: Stack, token: str = ADMIN_TOKEN) -> Any:
    return stack.client.get("/tab/assistant/overview", headers=bearer(session_of(stack, token)))


def test_waiting_suggestions_come_most_asked_first(pair: Any) -> None:
    stack, _ = pair
    body = listed(stack, query="?status=waiting").json()
    assert [(s["asked"], s["title"]) for s in body["suggestions"]] == [
        (2, "Do you rent out cargo bikes?"),
        (1, "Is there a deposit for a cargo bike?"),
    ]


def test_the_overview_counts_found_closed_and_waiting_and_what_the_home_says_was_used(
    pair: Any,
) -> None:
    stack, book = pair
    session = session_of(stack, ADMIN_TOKEN)
    assert posted(stack, "/tab/assistant/suggestions/1/approve", session).status_code == 200
    book.used_total = 7
    gaps = overview(stack).json()["gaps"]
    # Two suggestions written and one repeat joined; one approved; one still waiting.
    assert gaps == {"found": 3, "closed": 1, "waiting": 1, "used": 7}


def test_used_in_replies_is_empty_while_approved_answers_have_no_home(tmp_path: Path) -> None:
    suggester = FakeSuggester()
    stack = build_stack(tmp_path, history_token=AGENT_TOKEN, suggester=suggester)
    try:
        made(stack, suggester, 20)
        assert overview(stack).json()["gaps"] == {
            "found": 1,
            "closed": 0,
            "waiting": 1,
            "used": None,
        }
    finally:
        stack.parts.store.close()


def test_suggestions_older_than_seven_days_are_not_in_the_figures(pair: Any) -> None:
    stack, _ = pair
    session = session_of(stack, ADMIN_TOKEN)
    assert posted(stack, "/tab/assistant/suggestions/1/approve", session).status_code == 200
    stack.clock.offset += timedelta(days=8).total_seconds()
    gaps = overview(stack).json()["gaps"]
    assert (gaps["found"], gaps["closed"], gaps["waiting"]) == (0, 0, 1)


def test_a_service_without_suggestions_has_no_figures_to_show(tmp_path: Path) -> None:
    stack = build_stack(tmp_path)
    try:
        body = overview(stack).json()
        assert body["gaps"] == {"found": 0, "closed": 0, "waiting": 0, "used": None}
        assert listed(stack).json()["written"] is False
    finally:
        stack.parts.store.close()


def test_approving_adds_an_answer_with_its_use_count_and_removing_takes_it_back(
    pair: Any,
) -> None:
    stack, book = pair
    session = session_of(stack, ADMIN_TOKEN)
    book.uses = {1: 4}
    done = posted(stack, "/tab/assistant/suggestions/1/approve", session)
    assert (done.status_code, done.json()["status"]) == (200, "approved")
    body = listed(stack).json()
    assert body["can_approve"]
    assert body["can_remove"]
    [answer] = body["answers"]
    assert (answer["title"], answer["used"], answer["suggestion"]) == (
        "Do you rent out cargo bikes?",
        4,
        1,
    )
    gone = posted(stack, f"/tab/assistant/answers/{answer['id']}/remove", session)
    assert gone.status_code == 200
    assert listed(stack).json()["answers"] == []
    again = posted(stack, f"/tab/assistant/answers/{answer['id']}/remove", session)
    assert again.status_code == 404


def test_removing_is_refused_while_there_is_no_home(tmp_path: Path) -> None:
    stack = build_stack(tmp_path, history_token=AGENT_TOKEN, suggester=FakeSuggester())
    try:
        session = session_of(stack, ADMIN_TOKEN)
        assert posted(stack, "/tab/assistant/answers/1/remove", session).status_code == 409
        assert listed(stack).json()["can_remove"] is False
    finally:
        stack.parts.store.close()


def test_only_an_administrator_reads_the_figures_or_removes_an_answer(pair: Any) -> None:
    stack, _ = pair
    session = session_of(stack, ADMIN_TOKEN)
    assert posted(stack, "/tab/assistant/suggestions/1/approve", session).status_code == 200
    assert overview(stack, OTHER_AGENT_TOKEN).status_code == 403
    other = session_of(stack, OTHER_AGENT_TOKEN)
    assert posted(stack, "/tab/assistant/answers/1/remove", other).status_code == 403
    assert len(listed(stack).json()["answers"]) == 1
    cross = stack.client.post(
        "/tab/assistant/answers/1/remove",
        headers={"Authorization": f"Bearer {session}", "Origin": "https://other.example"},
    )
    assert cross.status_code == 403
    assert len(listed(stack).json()["answers"]) == 1


def test_no_response_holds_the_visitors_own_words(pair: Any) -> None:
    stack, _ = pair
    session = session_of(stack, ADMIN_TOKEN)
    posted(stack, "/tab/assistant/suggestions/1/approve", session)
    seen = [
        listed(stack).text,
        overview(stack).text,
        posted(stack, "/tab/assistant/suggestions/3/try", session).text,
    ]
    for text in seen:
        assert ASKED not in text
