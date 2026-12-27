"""A Messenger inbox (Chatwoot's ``Channel::FacebookPage``), over a fake Chatwoot.

Nothing here talks to Meta: Chatwoot does that, and the fake stands in for
Chatwoot with the shapes v4.20.3 gives a Messenger conversation. Three things
differ from the website widget, and each has a test class:

- staff can reply from Meta Business Suite or the Facebook app, which reaches
  Chatwoot as an "echo" with no sender, and must silence the bot like a reply
  typed in Chatwoot;
- visitors send photos, voice notes and stickers with no text, which must
  reach a person, not vanish;
- Meta refuses a reply sent more than 24 hours after the visitor's last
  message, so the draft tab refuses to send one rather than send and fail.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.chatwoot.conftest import Stack, build_stack, echo_payload, message_payload
from tests.chatwoot.test_tab import discard, drafts, first_draft, rejected, send, session_of

MESSENGER = "Channel::FacebookPage"
QUESTION = "What are your opening hours?"
DAMAGE = "The drill I borrowed stopped working and burned my hand"
HOUR = 3600.0


def last_decision(stack: Stack) -> str:
    return str(stack.audit.records[-1].decision)


def on_messenger(
    stack: Stack, conversation_id: int, message_id: int, text: str, *, attachments: int = 0
) -> Any:
    """The visitor writes on the Page; Chatwoot records it and tells the bot."""
    if conversation_id not in stack.chatwoot.conversations:
        stack.chatwoot.conversation(conversation_id, channel=MESSENGER)
    stack.chatwoot.message(message_id, conversation_id, text, attachments=attachments)
    return stack.webhook(
        message_payload(conversation_id, message_id, text, attachments=attachments)
    )


def staff_reply_from_the_page(stack: Stack, conversation_id: int, message_id: int) -> Any:
    """Staff answer in Meta Business Suite; Chatwoot records the echo and tells the bot."""
    stack.chatwoot.message(message_id, conversation_id, "We'll call you", message_type=1, echo=True)
    return stack.webhook(echo_payload(conversation_id, message_id))


class TestAStaffReplyFromOutsideChatwoot:
    def test_silences_the_bot_like_a_reply_typed_in_chatwoot(self, stack: Stack) -> None:
        on_messenger(stack, 12, 300, QUESTION)
        assert last_decision(stack) == "answered"
        before = len(stack.chatwoot.writes)
        staff_reply_from_the_page(stack, 12, 301)
        assert last_decision(stack) == "person_replied"
        # The reply moves the conversation, still in the bot's queue, into the person's.
        assert stack.chatwoot.writes[before:] == [("status", 12, "open")]
        before = len(stack.chatwoot.writes)
        on_messenger(stack, 12, 302, QUESTION)
        assert last_decision(stack) == "left_for_person"
        assert stack.chatwoot.writes[before:] == [], "the bot says nothing"

    def test_a_forged_echo_is_refused_after_the_re_fetch(self, stack: Stack) -> None:
        # Signed, but Chatwoot says message 301 came from the visitor.
        on_messenger(stack, 12, 300, QUESTION)
        stack.chatwoot.message(301, 12, "hello")
        stack.webhook(echo_payload(12, 301))
        assert stack.client.get("/metrics").json()["webhooks_rejected"] == {
            "re-fetched message is not from a person": 1
        }
        assert last_decision(stack) == "answered"

    def test_an_outgoing_message_with_no_sender_and_no_echo_flag_does_not_silence(
        self, stack: Stack
    ) -> None:
        # Signed as an echo, but Chatwoot's copy has no echo flag: something
        # Chatwoot itself posted (an automation), not a person.
        on_messenger(stack, 12, 300, QUESTION)
        stack.chatwoot.message(301, 12, "x", message_type=1, sender_type=None)
        stack.webhook(echo_payload(12, 301))
        assert stack.client.get("/metrics").json()["webhooks_rejected"] == {
            "re-fetched message is not from a person": 1
        }
        on_messenger(stack, 12, 302, QUESTION)
        assert last_decision(stack) == "answered"


class TestAPhotoWithNoText:
    def test_is_handed_to_a_person_with_the_holding_message(self, stack: Stack) -> None:
        on_messenger(stack, 11, 201, "", attachments=1)
        record = stack.audit.records[-1]
        assert (record.decision, record.guard, record.reason) == (
            "handed_off",
            "empty_message",
            "attachment with no text",
        )
        (holding,) = stack.chatwoot.public_messages(11)
        assert "A volunteer will read your message" in holding
        assert stack.chatwoot.conversations[11]["status"] == "open"
        assert "handoff" in stack.chatwoot.conversations[11]["labels"]
        assert [kind for kind, cid, _ in stack.chatwoot.writes if cid == 11][-2:] == [
            "status",
            "assign",
        ]

    def test_an_older_photo_is_read_from_the_signed_webhook(self, stack: Stack) -> None:
        # Chatwoot's latest is already a newer message, so the service acts
        # on the signed body, which lists the attachment.
        stack.chatwoot.conversation(11, channel=MESSENGER)
        stack.chatwoot.message(201, 11, "", attachments=1)
        stack.chatwoot.message(202, 11, "a newer message")
        stack.webhook(message_payload(11, 201, "", attachments=1))
        assert stack.audit.records[-1].reason == "attachment with no text"
        assert last_decision(stack) == "handed_off"

    def test_a_photo_with_a_question_is_answered_from_the_text(self, stack: Stack) -> None:
        on_messenger(stack, 11, 201, QUESTION, attachments=1)
        assert last_decision(stack) == "answered"

    def test_a_message_with_nothing_at_all_is_still_dropped(self, stack: Stack) -> None:
        on_messenger(stack, 11, 201, "")
        assert last_decision(stack) == "dropped"
        assert stack.chatwoot.public_messages(11) == []
        assert stack.chatwoot.notes(11) == []

    def test_the_hand_off_carries_no_attachment_detail(self, stack: Stack) -> None:
        on_messenger(stack, 11, 201, "", attachments=1)
        for _, _, body in stack.chatwoot.writes:
            assert "image" not in str(body)


@pytest.fixture
def held_on_messenger(tmp_path: Path) -> Iterator[Stack]:
    """A draft held in a Messenger conversation (20), answering message 400."""
    stack = build_stack(tmp_path, mode="draft")
    stack.chatwoot.conversation(20, channel=MESSENGER)
    stack.chatwoot.message(400, 20, QUESTION)
    stack.webhook(message_payload(20, 400, QUESTION))
    yield stack
    stack.parts.store.close()


class TestTheReplyWindow:
    def test_a_draft_approved_inside_24_hours_is_sent(self, held_on_messenger: Stack) -> None:
        stack = held_on_messenger
        stack.clock.offset = 23 * HOUR
        session = session_of(stack)
        response = send(stack, session, first_draft(stack, session))
        assert response.status_code == 200, response.text
        assert len(stack.chatwoot.public_messages(20)) == 1

    def test_a_draft_approved_after_24_hours_is_refused_with_what_to_do(
        self, held_on_messenger: Stack
    ) -> None:
        stack = held_on_messenger
        stack.clock.offset = 25 * HOUR
        session = session_of(stack)
        draft = first_draft(stack, session)
        response = send(stack, session, draft)
        assert response.status_code == 409
        error = response.json()["error"]
        assert "Messenger" in error
        assert "24 hours" in error
        assert "Nothing was sent" in error
        assert "reply in Chatwoot" in error
        assert stack.chatwoot.public_messages(20) == []
        assert rejected(stack) == {"outside the reply window": 1}
        # The draft still waits, so a person can discard it.
        assert first_draft(stack, session)["id"] == draft["id"]
        assert discard(stack, session, first_draft(stack, session)).status_code == 200

    def test_the_window_runs_from_the_visitors_last_message(self, held_on_messenger: Stack) -> None:
        # The visitor wrote again an hour ago (handled while the draft waited):
        # Chatwoot's window is open again, so the older draft may go.
        stack = held_on_messenger
        stack.clock.offset = 30 * HOUR
        stack.chatwoot.message(401, 20, "Thanks!", created_at=int(stack.clock() - HOUR))
        session = session_of(stack)
        draft = next(d for d in drafts(stack, session, 20).json()["drafts"])
        assert send(stack, session, draft).status_code == 200

    def test_website_chat_has_no_window(self, tmp_path: Path) -> None:
        stack = build_stack(tmp_path, mode="draft")
        try:
            stack.visitor_says(20, 400, QUESTION)
            stack.clock.offset = 72 * HOUR
            session = session_of(stack)
            response = send(stack, session, first_draft(stack, session))
            assert response.status_code == 200, response.text
            assert len(stack.chatwoot.public_messages(20)) == 1
        finally:
            stack.parts.store.close()

    @pytest.mark.parametrize(("channel", "name"), [("Channel::Instagram", "Instagram")])
    def test_other_channels_with_a_window_are_named(
        self, tmp_path: Path, channel: str, name: str
    ) -> None:
        stack = build_stack(tmp_path, mode="draft")
        try:
            stack.chatwoot.conversation(20, channel=channel)
            stack.visitor_says(20, 400, QUESTION)
            stack.clock.offset = 25 * HOUR
            session = session_of(stack)
            response = send(stack, session, first_draft(stack, session))
            assert response.status_code == 409
            assert response.json()["error"].startswith(f"{name} only accepts")
        finally:
            stack.parts.store.close()


class TestAnEchoWithNoWords:
    """An echo with no sender and no text (sent from outside Chatwoot) does not pause the bot."""

    def test_is_ignored_and_the_bot_keeps_answering(self, stack: Stack) -> None:
        stack.chatwoot.conversation(13, channel=MESSENGER)
        stack.chatwoot.message(310, 13, "", message_type=1, echo=True)
        stack.webhook(echo_payload(13, 310, ""))
        assert stack.audit.records == []
        on_messenger(stack, 13, 311, QUESTION)
        assert last_decision(stack) == "answered"
