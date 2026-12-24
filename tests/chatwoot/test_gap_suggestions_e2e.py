"""A person answers what the assistant could not, and an administrator reviews the suggestion.

Intent: INC-134's plan - a reply after a hand-off becomes one suggestion written from the
person's own words (read through the history token), kept encrypted, listed to administrators
only, editable with the checks again, and approvable into the approved answers.
Runs the real service over a fake Chatwoot.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from inbox_core.chatwoot.settings import SettingsError
from inbox_core.suggestions import SuggestionDraft, SuggestionRequest
from tests.chatwoot.conftest import (
    PUBLIC_ORIGIN,
    Stack,
    build_stack,
    message_payload,
    resolved_payload,
)
from tests.chatwoot.fake import ADMIN_TOKEN, AGENT_TOKEN, OTHER_AGENT_TOKEN
from tests.chatwoot.test_live_settings import SETTINGS, get, publish
from tests.chatwoot.test_tab import bearer, session_of
from tests.suggestions.support import REPLY, FakeSuggester, draft_of

CONVERSATION = 20
ASKED = "Are penguins welcome at the aquarium?"


def posted(stack: Stack, path: str, session: str, body: dict[str, Any] | None = None) -> Any:
    return stack.client.post(path, json=body or {}, headers=bearer(session))


@pytest.fixture
def written(tmp_path: Path) -> Any:
    """A service where a visitor's question was handed off, answered by a person and resolved."""
    suggester = FakeSuggester()
    stack = build_stack(tmp_path, history_token=AGENT_TOKEN, suggester=suggester)
    stack.chatwoot.conversation(CONVERSATION, contact_name="Visitor Example")
    stack.visitor_says(CONVERSATION, 1000, ASKED)
    stack.chatwoot.message(1001, CONVERSATION, REPLY, message_type=1, sender_type="User")
    stack.webhook(
        message_payload(CONVERSATION, 1001, REPLY, message_type="outgoing", sender_type="user")
    )
    yield stack, suggester
    stack.parts.store.close()


def listed(stack: Stack, token: str = ADMIN_TOKEN, query: str = "") -> Any:
    session = session_of(stack, token)
    return stack.client.get(f"/tab/assistant/suggestions{query}", headers=bearer(session))


def resolve(stack: Stack) -> None:
    assert stack.webhook(resolved_payload(CONVERSATION)).status_code == 200


def test_nothing_is_written_while_the_conversation_is_open_and_recent(written: Any) -> None:
    stack, suggester = written
    assert suggester.calls == 0
    assert listed(stack).json()["suggestions"] == []


def test_resolving_writes_one_suggestion_from_the_persons_words(written: Any) -> None:
    stack, suggester = written
    resolve(stack)
    assert suggester.calls == 1
    assert suggester.last is not None
    assert suggester.last.question == ASKED
    assert suggester.last.replies == (REPLY,)
    body = listed(stack).json()
    [one] = body["suggestions"]
    assert (one["status"], one["trigger"], one["asked"], one["conversation"]) == (
        "waiting",
        "handoff_gap",
        1,
        CONVERSATION,
    )
    assert one["title"] == "Do you rent out cargo bikes?"
    assert body["can_approve"] is True
    resolve(stack)
    assert suggester.calls == 1


def test_the_visitors_name_in_the_answer_is_removed_before_it_is_kept(tmp_path: Path) -> None:
    suggester = FakeSuggester(
        draft=draft_of(
            answer="Yes, Visitor Example can rent cargo bikes for a weekend at 40 dollars a day."
        )
    )
    stack = build_stack(tmp_path, history_token=AGENT_TOKEN, suggester=suggester)
    try:
        stack.chatwoot.conversation(CONVERSATION, contact_name="Visitor Example")
        stack.visitor_says(CONVERSATION, 1000, ASKED)
        stack.chatwoot.message(1001, CONVERSATION, REPLY, message_type=1, sender_type="User")
        stack.webhook(
            message_payload(CONVERSATION, 1001, REPLY, message_type="outgoing", sender_type="user")
        )
        resolve(stack)
        [one] = listed(stack).json()["suggestions"]
        assert "Visitor Example" not in one["answer"]
    finally:
        stack.parts.store.close()


def test_only_an_administrator_sees_or_changes_suggestions(written: Any) -> None:
    stack, _ = written
    resolve(stack)
    assert listed(stack, OTHER_AGENT_TOKEN).status_code == 403
    assert stack.client.get("/tab/assistant/suggestions").status_code == 401
    other = session_of(stack, OTHER_AGENT_TOKEN)
    bodies: dict[str, dict[str, Any]] = {
        "approve": {},
        "try": {},
        "reject": {"reason": "wrong"},
        "edit": {"title": "A title", "keywords": ["word"], "answer": "An answer of some length."},
    }
    for action, body in bodies.items():
        response = posted(stack, f"/tab/assistant/suggestions/1/{action}", other, body)
        assert response.status_code == 403, action
    assert listed(stack).json()["suggestions"][0]["status"] == "waiting"


def test_a_request_from_another_origin_changes_nothing(written: Any) -> None:
    stack, _ = written
    resolve(stack)
    session = session_of(stack, ADMIN_TOKEN)
    response = stack.client.post(
        "/tab/assistant/suggestions/1/reject",
        json={"reason": "wrong"},
        headers={"Authorization": f"Bearer {session}", "Origin": "https://other.example"},
    )
    assert response.status_code == 403
    assert listed(stack).json()["suggestions"][0]["status"] == "waiting"
    assert PUBLIC_ORIGIN


def test_approving_moves_the_suggestion_into_the_approved_answers(written: Any) -> None:
    stack, _ = written
    resolve(stack)
    session = session_of(stack, ADMIN_TOKEN)
    response = posted(stack, "/tab/assistant/suggestions/1/approve", session)
    assert response.status_code == 200
    assert listed(stack).json()["suggestions"][0]["status"] == "approved"
    [kept] = stack.client.get("/tab/assistant/answers", headers=bearer(session)).json()["answers"]
    assert kept["title"] == "Do you rent out cargo bikes?"


def test_an_edit_passes_the_checks_again(written: Any) -> None:
    stack, _ = written
    resolve(stack)
    session = session_of(stack, ADMIN_TOKEN)
    edit = {
        "title": "Can I rent a cargo bike?",
        "keywords": ["cargo", "rent"],
        "answer": "Yes, cargo bikes rent for 45 dollars a day and need a deposit at the workshop.",
    }
    ok = posted(stack, "/tab/assistant/suggestions/1/edit", session, edit)
    assert ok.status_code == 200, ok.text
    assert ok.json()["title"] == "Can I rent a cargo bike?"
    secret = {**edit, "answer": "Yes, write to someone@example.com to rent a cargo bike."}
    refused = posted(stack, "/tab/assistant/suggestions/1/edit", session, secret)
    assert refused.status_code == 422
    assert "someone@example.com" not in refused.text
    assert listed(stack).json()["suggestions"][0]["title"] == "Can I rent a cargo bike?"


def test_a_rejection_records_its_reason_and_is_final(written: Any) -> None:
    stack, _ = written
    resolve(stack)
    session = session_of(stack, ADMIN_TOKEN)
    done = posted(stack, "/tab/assistant/suggestions/1/reject", session, {"reason": "one_off"})
    assert done.status_code == 200
    assert (done.json()["status"], done.json()["reject_reason"]) == ("rejected", "one_off")
    again = posted(stack, "/tab/assistant/suggestions/1/reject", session, {"reason": "wrong"})
    assert again.status_code == 409
    assert listed(stack, query="?status=waiting").json()["suggestions"] == []
    assert len(listed(stack, query="?status=rejected").json()["suggestions"]) == 1


def test_an_unknown_suggestion_is_not_found(written: Any) -> None:
    stack, _ = written
    session = session_of(stack, ADMIN_TOKEN)
    response = posted(stack, "/tab/assistant/suggestions/99/reject", session, {"reason": "wrong"})
    assert response.status_code == 404


def test_trying_a_suggestion_answers_from_it_and_sends_nothing(written: Any) -> None:
    stack, _ = written
    resolve(stack)
    session = session_of(stack, ADMIN_TOKEN)
    before = list(stack.chatwoot.writes)
    trial = posted(stack, "/tab/assistant/suggestions/1/try", session)
    assert trial.status_code == 200, trial.text
    assert set(trial.json()) == {"reply", "handed_off", "reason", "cited"}
    assert trial.json()["cited"] == ["suggestion-1"]
    assert not trial.json()["handed_off"]
    assert stack.chatwoot.writes == before


class TestAHeldDraft:
    """The draft tab's own actions count a person's work, in the same service."""

    @staticmethod
    def stack(tmp_path: Path) -> Stack:
        return build_stack(
            tmp_path, mode="draft", history_token=AGENT_TOKEN, suggester=FakeSuggester()
        )

    def test_a_draft_sent_edited_is_counted_with_the_draft_it_replaced(
        self, tmp_path: Path
    ) -> None:
        from tests.chatwoot.test_tab import first_draft, held, send

        stack = self.stack(tmp_path)
        try:
            held(stack)
            session = session_of(stack)
            draft = first_draft(stack, session)
            assert (
                send(stack, session, draft, text=draft["text"] + " Closed on holidays.").status_code
                == 200
            )
            [counted] = stack.parts.store.list()
            assert (counted.trigger, counted.status) == ("edited_fact", "candidate")
        finally:
            stack.parts.store.close()

    def test_a_draft_sent_as_written_is_not_counted(self, tmp_path: Path) -> None:
        from tests.chatwoot.test_tab import first_draft, held, send

        stack = self.stack(tmp_path)
        try:
            held(stack)
            session = session_of(stack)
            assert send(stack, session, first_draft(stack, session)).status_code == 200
            assert stack.parts.store.list() == ()
        finally:
            stack.parts.store.close()

    def test_a_person_writing_after_a_discarded_draft_is_counted(self, tmp_path: Path) -> None:
        from tests.chatwoot.test_tab import discard, first_draft, held

        stack = self.stack(tmp_path)
        try:
            held(stack)
            session = session_of(stack)
            assert discard(stack, session, first_draft(stack, session)).status_code == 200
            stack.chatwoot.message(900, 20, "Our own words", message_type=1, sender_type="User")
            stack.webhook(
                message_payload(20, 900, "x", message_type="outgoing", sender_type="user")
            )
            [counted] = stack.parts.store.list()
            assert counted.trigger == "discarded_own"
        finally:
            stack.parts.store.close()


class AtWriting(FakeSuggester):
    """Notes what the service had already done when the model was asked."""

    def __init__(self, seen: Callable[[], str]) -> None:
        super().__init__()
        self.seen = seen
        self.status_at_call = ""

    def suggest(self, request: SuggestionRequest) -> SuggestionDraft:
        self.status_at_call = self.seen()
        return super().suggest(request)


def test_the_conversation_is_given_back_before_a_suggestion_is_written(tmp_path: Path) -> None:
    holder: dict[str, Stack] = {}

    def status() -> str:
        found = holder["stack"].parts.store.get_conversation(1)
        return found.status if found else ""

    suggester = AtWriting(status)
    stack = build_stack(tmp_path, history_token=AGENT_TOKEN, suggester=suggester)
    holder["stack"] = stack
    try:
        stack.chatwoot.conversation(CONVERSATION)
        stack.visitor_says(CONVERSATION, 1000, ASKED)
        stack.chatwoot.message(1001, CONVERSATION, REPLY, message_type=1, sender_type="User")
        stack.webhook(
            message_payload(CONVERSATION, 1001, REPLY, message_type="outgoing", sender_type="user")
        )
        paused = stack.parts.store.get_conversation(1)
        assert paused is not None
        assert paused.status == "paused_manual"
        stack.chatwoot.conversations[CONVERSATION]["status"] = "resolved"
        resolve(stack)
        assert suggester.status_at_call == "bot"
    finally:
        stack.parts.store.close()


def test_without_the_history_token_nothing_is_counted_or_kept(tmp_path: Path) -> None:
    stack = build_stack(tmp_path)
    try:
        stack.chatwoot.conversation(CONVERSATION)
        stack.visitor_says(CONVERSATION, 1000, ASKED)
        stack.chatwoot.message(1001, CONVERSATION, REPLY, message_type=1, sender_type="User")
        stack.webhook(
            message_payload(CONVERSATION, 1001, REPLY, message_type="outgoing", sender_type="user")
        )
        assert stack.parts.store.list() == ()
        assert stack.parts.store.handoff_code(1) is None
        body = listed(stack).json()
        assert (body["suggestions"], body["can_approve"], body["written"]) == ([], True, False)
    finally:
        stack.parts.store.close()


def test_a_token_alone_does_not_turn_suggestions_on(tmp_path: Path) -> None:
    """A history client has the reader's token; only its own `[suggestions] enabled` writes."""
    suggester = FakeSuggester()
    stack = build_stack(tmp_path, history_token=AGENT_TOKEN, suggester=suggester, suggestions=False)
    try:
        stack.chatwoot.conversation(CONVERSATION)
        stack.visitor_says(CONVERSATION, 1000, ASKED)
        stack.chatwoot.message(1001, CONVERSATION, REPLY, message_type=1, sender_type="User")
        stack.webhook(
            message_payload(CONVERSATION, 1001, REPLY, message_type="outgoing", sender_type="user")
        )
        stack.chatwoot.conversations[CONVERSATION]["status"] = "resolved"
        resolve(stack)
        assert (suggester.calls, stack.parts.store.list()) == (0, ())
    finally:
        stack.parts.store.close()


def test_suggestions_switched_on_without_the_reader_token_stop_at_start_up(
    tmp_path: Path,
) -> None:
    with pytest.raises(SettingsError, match=r"suggestions\.enabled"):
        build_stack(tmp_path, suggester=FakeSuggester(), suggestions=True)


@pytest.mark.parametrize("deployed", [True, False])
def test_a_console_version_cannot_change_the_suggestions_switch(
    tmp_path: Path, deployed: bool
) -> None:
    """The switch is set in client.toml at deploy: team replies reach the provider only so."""
    stack = build_stack(
        tmp_path,
        history_token=AGENT_TOKEN,
        suggester=FakeSuggester(),
        suggestions=deployed,
    )
    try:
        current = get(stack, SETTINGS).json()
        draft = {**current["settings"], "suggestions": {"enabled": not deployed}}
        refused = publish(stack, draft, current["version"])
        assert refused.status_code == 422
        assert get(stack, SETTINGS).json()["version"] == current["version"]
        kept = {**current["settings"], "suggestions": {"enabled": deployed}}
        assert publish(stack, kept, current["version"], "same switch").status_code == 200
    finally:
        stack.parts.store.close()


def test_the_switch_and_the_token_without_a_model_count_and_write_nothing(tmp_path: Path) -> None:
    """The example keyword classifier is no model: no writer, so nothing is kept for one."""
    stack = build_stack(tmp_path, history_token=AGENT_TOKEN, suggestions=True)
    try:
        assert stack.parts.suggestion_writer is None
        stack.chatwoot.conversation(CONVERSATION)
        stack.visitor_says(CONVERSATION, 1000, ASKED)
        stack.chatwoot.message(1001, CONVERSATION, REPLY, message_type=1, sender_type="User")
        stack.webhook(
            message_payload(CONVERSATION, 1001, REPLY, message_type="outgoing", sender_type="user")
        )
        stack.chatwoot.conversations[CONVERSATION]["status"] = "resolved"
        resolve(stack)
        assert stack.parts.store.list() == ()
        assert stack.parts.store.handoff_code(1) is None
    finally:
        stack.parts.store.close()
