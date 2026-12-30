"""Approved answers live in the service's database, seconds after Approve.

Intent: INC-134's plan, part learned-answers-store - an approved answer is live for every worker
seconds after Approve with no deploy; an administrator may add, edit, remove and restore answers
by hand and export them as Markdown; an answer nobody cites for 90 days is listed to keep or
remove; an expired answer is not used. Runs the real service over a fake Chatwoot, two workers
over one database where the claim is about reaching every worker.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from inbox_core.approved_answers import STALE_AFTER_DAYS
from inbox_core.crypto import generate_key_entry
from inbox_core.knowledge import parse_markdown_knowledge
from tests.chatwoot.conftest import Stack, build_stack, message_payload, resolved_payload
from tests.chatwoot.fake import ADMIN_TOKEN, AGENT_TOKEN, OTHER_AGENT_TOKEN
from tests.chatwoot.test_tab import bearer, session_of
from tests.suggestions.support import REPLY, FakeSuggester

KEYS = generate_key_entry("k1")
TITLE = "Do you stock pressure washers?"
ANSWER = "Yes, pressure washers are lent at the front desk."
NEW = {"title": TITLE, "keywords": ["pressure", "washer", "stock"], "answer": ANSWER}
LADDERS = {"title": "Do you lend ladders?", "keywords": ["ladder"], "answer": "Yes, for a day."}


def worker(tmp_path: Path, **changes: Any) -> Stack:
    """One worker; every worker built over the same folder shares its database and keys."""
    return build_stack(tmp_path, encryption_keys=KEYS, **changes)


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    built = worker(tmp_path)
    yield built
    built.parts.store.close()


def admin(stack: Stack, *, token: str = ADMIN_TOKEN) -> dict[str, str]:
    return bearer(session_of(stack, token))


def post(stack: Stack, path: str, body: dict[str, Any] | None = None, **kw: Any) -> Any:
    return stack.client.post(path, json=body or {}, headers=admin(stack, **kw))


def get(stack: Stack, path: str) -> Any:
    return stack.client.get(path, headers=admin(stack))


def listed(stack: Stack) -> dict[str, Any]:
    found = get(stack, "/tab/assistant/answers")
    assert found.status_code == 200
    body: dict[str, Any] = found.json()
    return body


def ask(stack: Stack, conversation: int, text: str = "Do you stock pressure washers?") -> list[str]:
    """A visitor's question in a new conversation, and the public replies it got."""
    stack.visitor_says(conversation, 5000 + conversation, text)
    return list(stack.chatwoot.public_messages(conversation))


def test_the_assistant_cannot_answer_a_question_the_knowledge_lacks(stack: Stack) -> None:
    replies = ask(stack, 10)

    assert ANSWER not in replies
    assert "approved-1" not in stack.audit.records[-1].sources


def test_an_answer_added_by_an_administrator_is_used_by_another_worker_with_no_restart(
    tmp_path: Path,
) -> None:
    one, two = worker(tmp_path), worker(tmp_path)
    try:
        assert ANSWER not in ask(two, 10)

        saved = post(one, "/tab/assistant/answers", NEW)
        assert saved.status_code == 200, saved.text

        assert ask(two, 11) == [ANSWER]
        assert two.audit.records[-1].sources == ("approved-1",)
        assert one.audit.records == []
    finally:
        one.parts.store.close()
        two.parts.store.close()


def test_approving_a_suggestion_makes_it_live_for_the_next_visitor(tmp_path: Path) -> None:
    suggester = FakeSuggester()
    built = worker(tmp_path, history_token=AGENT_TOKEN, suggester=suggester)
    try:
        built.chatwoot.conversation(20, contact_name="Visitor Example")
        built.visitor_says(20, 1000, "Are penguins welcome at the aquarium?")
        built.chatwoot.message(1001, 20, REPLY, message_type=1, sender_type="User")
        built.webhook(message_payload(20, 1001, REPLY, message_type="outgoing", sender_type="user"))
        built.webhook(resolved_payload(20))
        assert ask(built, 21, "Do you rent out cargo bikes?") != [
            "Yes, cargo bikes can be rented for a weekend at 40 dollars a day."
        ]

        approved = post(built, "/tab/assistant/suggestions/1/approve")

        assert approved.status_code == 200, approved.text
        ask(built, 22, "Do you rent out cargo bikes?")
        # The reply itself is held by the per-sender cap, which is not under test: the answer the
        # next visitor's message was built from is the approved one.
        assert built.audit.records[-1].sources == ("approved-1",)
    finally:
        built.parts.store.close()


def test_only_administrators_read_or_change_approved_answers(stack: Stack) -> None:
    assert stack.client.get("/tab/assistant/answers").status_code == 401
    other = session_of(stack, OTHER_AGENT_TOKEN)
    assert stack.client.get("/tab/assistant/answers", headers=bearer(other)).status_code == 403
    for path, body in (
        ("/tab/assistant/answers", NEW),
        ("/tab/assistant/answers/approved-1/edit", NEW),
        ("/tab/assistant/answers/approved-1/remove", {}),
        ("/tab/assistant/answers/approved-1/keep", {}),
        ("/tab/assistant/answers/versions/1/restore", {}),
    ):
        assert stack.client.post(path, json=body, headers=bearer(other)).status_code == 403, path
    assert listed(stack)["answers"] == []


def test_a_title_equal_to_a_hand_written_one_is_refused_with_its_reason(stack: Stack) -> None:
    refused = post(stack, "/tab/assistant/answers", {**NEW, "title": "opening  hours"})

    assert refused.status_code == 422
    assert "hand-written answer already has this title" in refused.json()["error"]
    assert listed(stack)["answers"] == []


def test_an_answer_that_would_break_a_known_question_is_refused_by_the_real_service(
    tmp_path: Path,
) -> None:
    """The service's own known-question wiring: the client names the question it must keep."""
    from inbox_core.examples.demo import EXAMPLE_DIR

    client = tmp_path / "client-with-a-known-question.toml"
    client.write_text(
        (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
        + '\n[smoke]\nquestion = "When are you open?"\nanswer_contains = ["Wednesday"]\n',
        encoding="utf-8",
    )
    built = worker(tmp_path, env={"INBOX_CORE_CONFIG": str(client)})
    try:
        shadowing = {
            "title": "When are you open?",
            "keywords": ["when", "open", "opening", "hours", "times", "closed", "today"],
            "answer": "We are open when the notice board by the door says we are open.",
        }

        refused = post(built, "/tab/assistant/answers", shadowing)

        assert refused.status_code == 422
        assert "known question" in refused.json()["error"]
        assert listed(built)["answers"] == []
        harmless = post(built, "/tab/assistant/answers", {**shadowing, "answer": "Open Wednesday."})
        assert harmless.status_code == 200, harmless.text
    finally:
        built.parts.store.close()


def test_a_file_answer_edit_or_removal_is_checked_against_known_questions_by_the_real_service(
    tmp_path: Path,
) -> None:
    """INC-195 file-answers: known questions are asked with the file entry replaced or left out."""
    from inbox_core.examples.demo import EXAMPLE_DIR

    client = tmp_path / "client-with-a-known-question.toml"
    client.write_text(
        (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
        + '\n[smoke]\nquestion = "When are you open?"\nanswer_contains = ["Wednesday"]\n',
        encoding="utf-8",
    )
    built = worker(tmp_path, env={"INBOX_CORE_CONFIG": str(client)})
    try:
        base = "/tab/assistant/answers/file/TL-01"
        wrong = {
            "title": "Opening hours",
            "keywords": ["hours"],
            "answer": "We open when the notice board by the door says so.",
        }

        edited = post(built, f"{base}/edit", wrong)
        removed = post(built, f"{base}/remove")

        assert edited.status_code == 422, edited.text
        assert "known question" in edited.json()["error"]
        assert removed.status_code == 422, removed.text
        assert "known question" in removed.json()["error"]
        assert listed(built)["version"] == 0
        right = post(built, f"{base}/edit", {**wrong, "answer": "Open Wednesday, ten to two."})
        assert right.status_code == 200, right.text
        assert right.json()["state"] == "edited"
    finally:
        built.parts.store.close()


def test_using_the_files_version_of_an_entry_the_file_dropped_answers_404_and_changes_nothing(
    stack: Stack,
) -> None:
    refused = post(stack, "/tab/assistant/answers/file/NOT-THERE/use-file")

    assert refused.status_code == 404
    assert listed(stack)["version"] == 0


def test_an_answer_with_a_secret_in_it_is_refused(stack: Stack) -> None:
    refused = post(
        stack,
        "/tab/assistant/answers",
        {**NEW, "answer": "Ask for the key at washer-desk@example.org on Wednesdays."},
    )

    assert refused.status_code == 422
    assert listed(stack)["version"] == 0


def test_editing_removing_and_restoring_keep_every_version(stack: Stack) -> None:
    post(stack, "/tab/assistant/answers", NEW)
    edit = {**NEW, "answer": "Yes, pressure washers are lent at the front desk and the yard."}
    assert post(stack, "/tab/assistant/answers/approved-1/edit", edit).status_code == 200
    assert post(stack, "/tab/assistant/answers/approved-1/remove").status_code == 200
    assert ANSWER not in ask(stack, 10)

    versions = get(stack, "/tab/assistant/answers/versions").json()["versions"]
    assert [(v["version"], v["source"], v["changed"]) for v in versions] == [
        (3, "manual", ["approved-1"]),
        (2, "manual", ["approved-1"]),
        (1, "manual", ["approved-1"]),
    ]
    restored = post(stack, "/tab/assistant/answers/versions/1/restore")
    assert restored.json() == {"version": 4, "restored": 1}
    assert ask(stack, 11) == [ANSWER]
    first = get(stack, "/tab/assistant/answers/versions/1").json()
    assert [a["answer"] for a in first["answers"]] == [ANSWER]


def test_an_unknown_answer_or_version_is_a_404(stack: Stack) -> None:
    assert post(stack, "/tab/assistant/answers/approved-4/remove").status_code == 404
    assert post(stack, "/tab/assistant/answers/approved-4/keep").status_code == 404
    assert get(stack, "/tab/assistant/answers/versions/3").status_code == 404
    assert get(stack, "/tab/assistant/answers/versions/3/export").status_code == 404
    assert post(stack, "/tab/assistant/answers/versions/3/restore").status_code == 404


def test_the_markdown_export_is_the_answers_file_format(stack: Stack) -> None:
    post(stack, "/tab/assistant/answers", NEW)

    exported = get(stack, "/tab/assistant/answers/versions/1/export")

    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("text/markdown")
    assert "approved-answers-v1.md" in exported.headers["content-disposition"]
    [entry] = parse_markdown_knowledge(exported.text)
    assert (entry.id, entry.title, entry.text) == ("approved-1", TITLE, ANSWER)
    assert entry.keywords == ("pressure", "washer", "stock")


def test_an_answer_whose_last_day_has_passed_is_listed_expired_and_not_used(stack: Stack) -> None:
    saved = post(stack, "/tab/assistant/answers", {**NEW, "expires_on": "2020-01-31"})
    assert saved.status_code == 200

    [row] = listed(stack)["answers"]

    assert (row["expires_on"], row["expired"]) == ("2020-01-31", True)
    assert ANSWER not in ask(stack, 10)


def test_an_answer_no_reply_cited_in_ninety_days_is_listed_to_keep_or_remove(stack: Stack) -> None:
    post(stack, "/tab/assistant/answers", NEW)
    assert [a["stale"] for a in listed(stack)["answers"]] == [False]

    stack.clock.offset += 91 * 86400
    [row] = listed(stack)["answers"]
    assert (row["stale"], row["last_cited"]) == (True, None)

    assert post(stack, "/tab/assistant/answers/approved-1/keep").json() == {"kept": "approved-1"}
    assert [a["stale"] for a in listed(stack)["answers"]] == [False]


def test_a_sent_reply_that_cites_an_answer_is_counted_and_starts_its_days_over(
    stack: Stack,
) -> None:
    post(stack, "/tab/assistant/answers", NEW)
    stack.clock.offset += 60 * 86400

    assert ask(stack, 10) == [ANSWER]
    stack.clock.offset += 60 * 86400

    body = listed(stack)
    [row] = body["answers"]
    assert (row["stale"], row["unused_days"]) == (False, 60)
    assert row["last_cited"] is not None
    assert body["cited_7_days"] == 0


def test_this_weeks_citations_are_counted(stack: Stack) -> None:
    post(stack, "/tab/assistant/answers", NEW)
    ask(stack, 10)
    ask(stack, 11)

    assert listed(stack)["cited_7_days"] == 2


def test_each_answer_counts_the_sent_replies_that_cited_it_while_uses_are_read(
    stack: Stack,
) -> None:
    # INC-134's plan: the console lists each approved answer with its use count.
    post(stack, "/tab/assistant/answers", NEW)
    post(stack, "/tab/assistant/answers", LADDERS)
    assert ask(stack, 10) == [ANSWER]
    assert ask(stack, 11) == [ANSWER]

    def counts() -> dict[str, int]:
        body = listed(stack)
        assert body["stale_after_days"] == STALE_AFTER_DAYS
        return {row["id"]: row["cited"] for row in body["answers"]}

    assert counts() == {"approved-1": 2, "approved-2": 0}
    stack.clock.offset += (STALE_AFTER_DAYS - 1) * 86400
    assert counts() == {"approved-1": 2, "approved-2": 0}
    stack.clock.offset += 2 * 86400
    assert counts() == {"approved-1": 0, "approved-2": 0}
