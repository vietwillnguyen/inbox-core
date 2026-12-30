"""Draft a reply: a person in the conversation asks for a held draft of the visitor's last message.

Intent: the task "Draft a reply on request in the conversation view" (part draft-on-demand of the
console plan). A press runs the answering steps once and holds the result as a draft with its
sources; nothing is sent without the person's click, nothing is written without a press, and the
knowledge, the cited-passage rule and the price and payment checks are the ones a message gets.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from inbox_core.chatwoot import service as service_module
from inbox_core.handlers import GenerationRequest
from inbox_core.prompts import REFUSAL_SENTINEL
from tests.chatwoot.conftest import Stack, build_stack, message_payload
from tests.chatwoot.fake import AGENT_TOKEN, OTHER_AGENT_TOKEN
from tests.chatwoot.test_tab import (
    SAME_ORIGIN,
    bearer,
    discard,
    drafts,
    first_draft,
    send,
    session_of,
)
from tests.suggestions.support import FakeSuggester

CONVERSATION = 20
QUESTION = "What are your opening hours?"
DRAFTED = "We are open on Wednesdays from 5pm to 8pm and on Saturdays from 10am to 2pm."
EDITED = DRAFTED + " The library is closed on public holidays."


@dataclass
class Scripted:
    """A generator that gives each call the next text, then the last one again."""

    texts: list[str]
    name: str = "scripted"
    seen: list[GenerationRequest] = field(default_factory=list)

    def generate(self, request: GenerationRequest) -> str:
        self.seen.append(request)
        return self.texts[min(len(self.seen), len(self.texts)) - 1]

    @property
    def purposes(self) -> list[str]:
        return [request.purpose for request in self.seen]


def handed_off(
    tmp_path: Path, *texts: str, message: str = QUESTION, model_asked: bool = True, **wiring: Any
) -> tuple[Stack, Scripted]:
    """A service where the assistant could not answer the visitor, so a person has it.

    The assistant's own model call, from the webhook, finds nothing when ``model_asked``; a
    message the rules hand off (money, an unsupported language) never reaches the model. The
    calls after it give ``texts``.
    """
    generator = Scripted([*([REFUSAL_SENTINEL] if model_asked else []), *(texts or (DRAFTED,))])
    stack = build_stack(tmp_path, generator=generator, **wiring)
    stack.chatwoot.conversation(CONVERSATION)
    stack.visitor_says(CONVERSATION, 400, message)
    assert stack.chatwoot.conversations[CONVERSATION]["status"] == "open"
    return stack, generator


def press(
    stack: Stack,
    session: str | None,
    *,
    conversation_id: int = CONVERSATION,
    headers: dict[str, str] | None = None,
) -> Any:
    sent = headers if headers is not None else (bearer(session) if session else {})
    return stack.client.post(f"/tab/conversations/{conversation_id}/draft-reply", headers=sent)


@pytest.fixture
def person(tmp_path: Path) -> Any:
    stack, generator = handed_off(tmp_path)
    yield stack, generator, session_of(stack)
    stack.parts.store.close()


def test_a_press_holds_one_draft_with_its_sources_and_sends_nothing(person: Any) -> None:
    stack, generator, session = person
    stack.chatwoot.records_sends = True
    sent_before = stack.chatwoot.public_messages(CONVERSATION)
    response = press(stack, session)
    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == "drafted"
    [draft] = drafts(stack, session, CONVERSATION).json()["drafts"]
    assert draft["text"] == DRAFTED
    assert draft["sources"][0]["id"] == "TL-01"
    assert draft["held_because"] == "a person asked for this draft"
    assert stack.chatwoot.public_messages(CONVERSATION) == sent_before
    assert generator.purposes == ["answer", "draft"]


def test_the_view_offers_the_button_only_where_a_press_would_work(person: Any) -> None:
    stack, _, session = person
    assert drafts(stack, session, CONVERSATION).json()["can_draft"] is True
    stack.chatwoot.conversations[CONVERSATION]["status"] = "pending"
    assert drafts(stack, session, CONVERSATION).json()["can_draft"] is False
    stack.chatwoot.conversations[CONVERSATION]["status"] = "resolved"
    assert drafts(stack, session, CONVERSATION).json()["can_draft"] is False


def test_the_person_sends_it_edited_and_a_second_send_changes_nothing(person: Any) -> None:
    stack, _, session = person
    stack.chatwoot.records_sends = True
    sent_before = stack.chatwoot.public_messages(CONVERSATION)
    press(stack, session)
    draft = first_draft(stack, session)
    sent = send(stack, session, draft, text=EDITED)
    assert sent.status_code == 200
    assert sent.json()["outcome"] == "sent_edited"
    assert send(stack, session, draft, text=EDITED).status_code == 409
    assert stack.chatwoot.public_messages(CONVERSATION) == [*sent_before, EDITED]


def test_a_discarded_draft_sends_nothing(person: Any) -> None:
    stack, _, session = person
    stack.chatwoot.records_sends = True
    sent_before = stack.chatwoot.public_messages(CONVERSATION)
    press(stack, session)
    assert discard(stack, session, first_draft(stack, session)).status_code == 200
    assert stack.chatwoot.public_messages(CONVERSATION) == sent_before
    assert drafts(stack, session, CONVERSATION).json()["drafts"] == []


def test_a_second_press_replaces_the_first_draft(tmp_path: Path) -> None:
    stack, generator = handed_off(tmp_path, DRAFTED, DRAFTED + " Come early.")
    try:
        session = session_of(stack)
        first = press(stack, session).json()
        second = press(stack, session).json()
        assert second["replaced"] == 1
        [only] = drafts(stack, session, CONVERSATION).json()["drafts"]
        assert only["id"] == second["draft_id"] != first["draft_id"]
        assert only["text"].endswith("Come early.")
        old = stack.parts.store.get_message(first["draft_id"])
        assert old is not None
        assert (old.review_outcome, old.reviewed_by) == ("expired", "replaced")
        assert generator.purposes == ["answer", "draft", "draft"]
    finally:
        stack.parts.store.close()


def test_a_press_replaces_the_draft_the_service_held_by_itself(tmp_path: Path) -> None:
    # Intent: the captain chose that a press replaces whichever draft waits for that message.
    generator = Scripted([DRAFTED, DRAFTED + " Come early."])
    stack = build_stack(tmp_path, mode="draft", generator=generator)
    try:
        stack.chatwoot.conversation(CONVERSATION)
        stack.visitor_says(CONVERSATION, 400, QUESTION)
        session = session_of(stack)
        [own] = drafts(stack, session, CONVERSATION).json()["drafts"]
        assert own["held_because"] != "a person asked for this draft"
        pressed = press(stack, session).json()
        assert (pressed["outcome"], pressed["replaced"]) == ("drafted", 1)
        [only] = drafts(stack, session, CONVERSATION).json()["drafts"]
        assert only["id"] == pressed["draft_id"] != own["id"]
        old = stack.parts.store.get_message(own["id"])
        assert old is not None
        assert (old.review_outcome, old.reviewed_by) == ("expired", "replaced")
    finally:
        stack.parts.store.close()


def test_a_draft_on_request_does_not_use_up_the_conversations_reply_cap(person: Any) -> None:
    stack, _, session = person
    found = stack.parts.store.find_conversation("chatwoot", str(CONVERSATION))
    assert found is not None
    before = found.bot_reply_count
    press(stack, session)
    press(stack, session)
    again = stack.parts.store.find_conversation("chatwoot", str(CONVERSATION))
    assert again is not None
    assert again.bot_reply_count == before


def test_it_drafts_on_a_money_topic_the_assistant_hands_to_a_person(tmp_path: Path) -> None:
    stack, _ = handed_off(
        tmp_path, message="Does it cost anything to borrow? When are you open?", model_asked=False
    )
    try:
        # The topic and the mention of money are why the assistant gave it to a person.
        assert [r.decision for r in stack.audit.records] == ["handed_off"]
        session = session_of(stack)
        response = press(stack, session)
        assert response.json()["outcome"] == "drafted"
        assert first_draft(stack, session)["text"] == DRAFTED
    finally:
        stack.parts.store.close()


def test_no_answer_in_the_knowledge_says_why_and_stores_nothing(tmp_path: Path) -> None:
    stack, _ = handed_off(tmp_path, REFUSAL_SENTINEL)
    try:
        session = session_of(stack)
        response = press(stack, session)
        assert response.status_code == 200
        body = response.json()
        assert body["outcome"] == "no_answer"
        assert body["code"] == "context_insufficient"
        assert "do not answer" in body["reason"]
        assert body["draft_id"] is None
        assert drafts(stack, session, CONVERSATION).json()["drafts"] == []
        assert stack.parts.store.held_for_review(1) == ()
    finally:
        stack.parts.store.close()


def test_a_question_nothing_in_the_knowledge_matches_is_not_sent_to_the_model(
    tmp_path: Path,
) -> None:
    stack, generator = handed_off(tmp_path, message="Are penguins welcome at the aquarium?")
    try:
        session = session_of(stack)
        body = press(stack, session).json()
        assert (body["outcome"], body["code"]) == ("no_answer", "low_score")
        assert generator.purposes == []
    finally:
        stack.parts.store.close()


def test_a_price_the_cited_entry_does_not_state_is_refused_and_nothing_is_kept(
    tmp_path: Path,
) -> None:
    stack, _ = handed_off(tmp_path, "We open Wednesday evenings, and a visit costs £5.")
    try:
        session = session_of(stack)
        body = press(stack, session).json()
        assert (body["outcome"], body["code"]) == ("no_answer", "unstated_price")
        assert drafts(stack, session, CONVERSATION).json()["drafts"] == []
    finally:
        stack.parts.store.close()


def test_a_bare_number_the_entry_does_not_state_is_refused_too(tmp_path: Path) -> None:
    stack, _ = handed_off(tmp_path, "We open Wednesday evenings and a visit is 12.")
    try:
        body = press(stack, session_of(stack)).json()
        assert (body["outcome"], body["code"]) == ("no_answer", "unstated_price")
    finally:
        stack.parts.store.close()


def test_a_message_in_a_language_the_assistant_does_not_support_gets_no_draft(
    tmp_path: Path,
) -> None:
    stack, generator = handed_off(
        tmp_path, message="Bonjour, quels sont vos horaires?", model_asked=False
    )
    try:
        body = press(stack, session_of(stack)).json()
        assert (body["outcome"], body["code"]) == ("no_answer", "language")
        assert generator.purposes == []
    finally:
        stack.parts.store.close()


class Failing:
    """A generator whose first call (the webhook's) finds nothing and whose later ones raise."""

    name = "failing"

    def __init__(self, message: str) -> None:
        self.message = message
        self.calls = 0

    def generate(self, request: GenerationRequest) -> str:
        self.calls += 1
        if self.calls == 1:
            return REFUSAL_SENTINEL
        raise RuntimeError(self.message)


@pytest.mark.parametrize(
    ("failure", "said"),
    [
        ("the daily budget is spent", "spend cap is used up"),
        ("connection reset", "could not be reached"),
    ],
)
def test_a_failed_model_call_says_why_and_keeps_no_draft(
    tmp_path: Path, failure: str, said: str
) -> None:
    stack = build_stack(tmp_path, generator=Failing(failure))
    try:
        stack.chatwoot.conversation(CONVERSATION)
        stack.visitor_says(CONVERSATION, 400, QUESTION)
        session = session_of(stack)
        body = press(stack, session).json()
        assert body["code"] == "generator_failed"
        assert said in body["reason"]
        assert drafts(stack, session, CONVERSATION).json()["drafts"] == []
    finally:
        stack.parts.store.close()


def test_a_follow_up_is_drafted_in_the_language_of_the_conversation(tmp_path: Path) -> None:
    # Intent: a follow-up a person already has is never triaged, so it has no language of its own.
    stack, generator = handed_off(tmp_path, message="Hola, ¿cuáles son sus horarios?")
    try:
        stack.visitor_says(CONVERSATION, 401, QUESTION)
        found = stack.parts.store.find_conversation("chatwoot", str(CONVERSATION))
        assert found is not None
        first, latest = [
            m for m in stack.parts.store.messages_in(found.id) if m.direction == "inbound"
        ]
        assert latest.language is None
        assert first.language == "es"
        assert press(stack, session_of(stack)).json()["outcome"] == "drafted"
        assert generator.seen[-1].language == "es"
        [draft] = stack.parts.store.held_for_review(found.id)
        assert draft.language == "es"
    finally:
        stack.parts.store.close()


def test_a_message_with_no_text_gets_its_own_reason(tmp_path: Path) -> None:
    stack, generator = handed_off(tmp_path)
    try:
        stack.chatwoot.message(401, CONVERSATION, "")
        stack.webhook(message_payload(CONVERSATION, 401, "", attachments=1, inbox=1))
        found = stack.parts.store.find_conversation("chatwoot", str(CONVERSATION))
        assert found is not None
        assert stack.parts.store.messages_in(found.id)[-1].provider_message_id == "401"
        body = press(stack, session_of(stack)).json()
        assert (body["outcome"], body["code"]) == ("no_answer", "no_text")
        assert "no text" in body["reason"]
        assert generator.purposes == ["answer"]
    finally:
        stack.parts.store.close()


def test_the_draft_call_carries_the_channel_and_inbox_of_the_conversation(person: Any) -> None:
    stack, generator, session = person
    press(stack, session)
    asked = generator.seen[-1]
    assert (asked.channel_kind, asked.inbox) == (generator.seen[0].channel_kind, "1")
    assert asked.channel_kind == "web_widget"


class TestWhoMayPress:
    """Every refusal also checks that the model was never asked and nothing was kept."""

    @staticmethod
    def untouched(stack: Stack, generator: Scripted) -> None:
        assert generator.purposes == ["answer"]
        assert stack.parts.store.held_for_review(1) == ()

    def test_nobody_without_a_session(self, person: Any) -> None:
        stack, generator, _ = person
        assert press(stack, None, headers=SAME_ORIGIN).status_code == 401
        self.untouched(stack, generator)

    def test_not_from_another_origin(self, person: Any) -> None:
        stack, generator, session = person
        elsewhere = {"Authorization": f"Bearer {session}", "Origin": "http://evil.example"}
        assert press(stack, session, headers=elsewhere).status_code == 403
        no_origin = {"Authorization": f"Bearer {session}"}
        assert press(stack, session, headers=no_origin).status_code == 403
        self.untouched(stack, generator)

    def test_not_an_agent_who_cannot_see_the_conversations_inbox(self, person: Any) -> None:
        stack, generator, _ = person
        other = session_of(stack, OTHER_AGENT_TOKEN)
        assert press(stack, other).status_code == 403
        self.untouched(stack, generator)

    @pytest.mark.parametrize("status", ["pending", "resolved", "snoozed"])
    def test_only_for_an_open_conversation(self, person: Any, status: str) -> None:
        stack, generator, session = person
        stack.chatwoot.conversations[CONVERSATION]["status"] = status
        assert press(stack, session).status_code == 409
        self.untouched(stack, generator)

    def test_not_in_an_inbox_that_is_off(self, tmp_path: Path) -> None:
        generator = Scripted([DRAFTED])
        stack = build_stack(tmp_path, mode="off", generator=generator)
        try:
            stack.chatwoot.conversation(CONVERSATION)
            stack.visitor_says(CONVERSATION, 400, QUESTION)
            stack.chatwoot.conversations[CONVERSATION]["status"] = "open"
            session = session_of(stack)
            assert drafts(stack, session, CONVERSATION).json()["can_draft"] is False
            response = press(stack, session)
            assert response.status_code == 409
            assert "off" in response.json()["error"]
            assert generator.purposes == []
        finally:
            stack.parts.store.close()

    def test_not_for_a_conversation_the_service_has_not_seen(self, person: Any) -> None:
        stack, generator, session = person
        stack.chatwoot.conversation(77)
        stack.chatwoot.conversations[77]["status"] = "open"
        assert press(stack, session, conversation_id=77).status_code == 409
        self.untouched(stack, generator)

    def test_not_when_the_visitors_message_is_no_longer_kept(self, person: Any) -> None:
        stack, generator, session = person
        found = stack.parts.store.find_conversation("chatwoot", str(CONVERSATION))
        assert found is not None
        stack.parts.store.erase_conversation(found.id)
        response = press(stack, session)
        assert response.status_code == 409
        assert "no longer kept" in response.json()["error"]
        self.untouched(stack, generator)

    def test_not_more_often_than_the_minute_allows(
        self, person: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stack, generator, session = person
        monkeypatch.setattr(service_module, "MAX_DRAFT_REQUESTS_PER_MINUTE", 2)
        assert [press(stack, session).status_code for _ in range(3)] == [200, 200, 429]
        assert generator.purposes == ["answer", "draft", "draft"]


class TestSuggestedAnswers:
    """A draft made on request is counted as a held draft is (INC-134's triggers)."""

    @staticmethod
    def stack(tmp_path: Path) -> tuple[Stack, str]:
        stack, _ = handed_off(tmp_path, history_token=AGENT_TOKEN, suggester=FakeSuggester())
        return stack, session_of(stack)

    def test_sent_edited_is_counted(self, tmp_path: Path) -> None:
        stack, session = self.stack(tmp_path)
        try:
            press(stack, session)
            send(stack, session, first_draft(stack, session), text=EDITED)
            [counted] = stack.parts.store.list()
            assert (counted.trigger, counted.status) == ("edited_fact", "candidate")
        finally:
            stack.parts.store.close()

    def test_sent_as_written_is_not(self, tmp_path: Path) -> None:
        stack, session = self.stack(tmp_path)
        try:
            press(stack, session)
            send(stack, session, first_draft(stack, session))
            assert stack.parts.store.list() == ()
        finally:
            stack.parts.store.close()

    def test_discarded_for_the_persons_own_reply_is_counted(self, tmp_path: Path) -> None:
        stack, session = self.stack(tmp_path)
        try:
            press(stack, session)
            discard(stack, session, first_draft(stack, session))
            stack.chatwoot.message(
                900, CONVERSATION, "Our own words", message_type=1, sender_type="User"
            )
            stack.webhook(
                message_payload(CONVERSATION, 900, "x", message_type="outgoing", sender_type="user")
            )
            [counted] = stack.parts.store.list()
            assert counted.trigger == "discarded_own"
        finally:
            stack.parts.store.close()

    def test_a_replaced_draft_is_not_a_discard(self, tmp_path: Path) -> None:
        stack, session = self.stack(tmp_path)
        try:
            press(stack, session)
            press(stack, session)
            counts = stack.parts.pipeline.drafts.outcomes(
                datetime.now(UTC) - timedelta(hours=1), datetime.now(UTC) + timedelta(hours=1)
            )
            assert (counts.discarded, counts.expired) == (0, 1)
            assert stack.parts.store.list() == ()
        finally:
            stack.parts.store.close()


def test_a_press_keeps_the_messages_text_out_of_logs_and_audit(
    person: Any, caplog: pytest.LogCaptureFixture
) -> None:
    stack, _, session = person
    caplog.set_level(logging.DEBUG)
    audited = len(stack.audit.records)
    press(stack, session)
    press(stack, session)
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert logged
    assert QUESTION not in logged
    assert "Wednesdays" not in logged
    assert len(stack.audit.records) == audited
