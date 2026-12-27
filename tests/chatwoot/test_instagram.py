"""An Instagram inbox (Chatwoot's ``Channel::Instagram``), over a fake Chatwoot.

Instagram works like Messenger (``test_messenger.py``): staff replies from the
Instagram app arrive as echoes, a photo goes to a person, and the reply window
is 24 hours. These tests cover what is Instagram's own, or matters most there:

- Chatwoot writes text of its own for a story mention or a shared post or
  story, which is not the visitor's question;
- a message of a kind Meta does not pass on arrives empty, and must still
  reach a person;
- Meta takes at most 1,000 bytes of text per Instagram message (2,000
  characters on Messenger), so a longer reply goes out in parts, in order.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from inbox_core.chatwoot.meta import INSTAGRAM_BYTES, MESSENGER_CHARACTERS
from tests.chatwoot.conftest import Stack, build_stack, echo_payload, message_payload
from tests.chatwoot.test_tab import first_draft, send, session_of

INSTAGRAM = "Channel::Instagram"
QUESTION = "What are your opening hours?"
STORY_MENTION = "example.visitor mentioned you in the story: "
# Vietnamese, as many Vietnam Hearts visitors write: one Instagram message
# cannot hold it (about 1,500 bytes of UTF-8 in 1,100 characters).
PARAGRAPH = (
    "Chào bạn! Cảm ơn bạn đã nhắn tin cho chúng tôi. "
    "Thư viện dụng cụ mở cửa từ thứ Ba đến thứ Sáu, từ tám giờ sáng đến sáu giờ chiều, "
    "và thứ Bảy từ chín giờ sáng đến bốn giờ chiều."
)
LONG_REPLY = "\n\n".join([PARAGRAPH] * 6)


def last_decision(stack: Stack) -> str:
    return str(stack.audit.records[-1].decision)


def on_instagram(
    stack: Stack,
    conversation_id: int,
    message_id: int,
    text: str,
    *,
    attachments: int = 0,
    attributes: dict[str, Any] | None = None,
) -> Any:
    """Chatwoot records an Instagram direct message and tells the bot."""
    if conversation_id not in stack.chatwoot.conversations:
        stack.chatwoot.conversation(conversation_id, channel=INSTAGRAM)
    stack.chatwoot.message(
        message_id, conversation_id, text, attachments=attachments, attributes=attributes
    )
    payload = message_payload(conversation_id, message_id, text, attachments=attachments)
    payload["content_attributes"] = dict(attributes or {})
    return stack.webhook(payload)


class TestWordsChatwootWrote:
    @pytest.mark.parametrize(
        ("image_type", "text"),
        [
            ("story_mention", STORY_MENTION),
            ("ig_post", "Shared post"),
            ("ig_story", "Shared story"),
        ],
    )
    def test_go_to_a_person_like_a_photo(self, stack: Stack, image_type: str, text: str) -> None:
        on_instagram(stack, 30, 500, text, attachments=1, attributes={"image_type": image_type})
        record = stack.audit.records[-1]
        assert (record.decision, record.reason) == ("handed_off", "attachment with no text")
        (holding,) = stack.chatwoot.public_messages(30)
        assert "A volunteer will read your message" in holding
        assert "handoff" in stack.chatwoot.conversations[30]["labels"]

    def test_count_as_an_attachment_even_when_chatwoot_kept_no_file(self, stack: Stack) -> None:
        on_instagram(stack, 30, 500, "Shared post", attributes={"image_type": "ig_post"})
        assert stack.audit.records[-1].reason == "attachment with no text"

    def test_are_read_from_the_signed_webhook_for_an_older_message(self, stack: Stack) -> None:
        # Chatwoot's latest is already a newer message, so the service reads
        # the signed body, which carries the same marks.
        stack.chatwoot.conversation(30, channel=INSTAGRAM)
        stack.chatwoot.message(500, 30, STORY_MENTION, attachments=1)
        stack.chatwoot.message(501, 30, "a newer message")
        payload = message_payload(30, 500, STORY_MENTION, attachments=1)
        payload["content_attributes"] = {"image_type": "story_mention"}
        stack.webhook(payload)
        assert stack.audit.records[-1].reason == "attachment with no text"

    def test_a_reply_to_a_story_is_answered_from_the_visitors_words(self, stack: Stack) -> None:
        on_instagram(
            stack, 30, 500, QUESTION, attachments=1, attributes={"image_type": "ig_story_reply"}
        )
        assert last_decision(stack) == "answered"


class TestAMessageMetaDoesNotPassOn:
    def test_reaches_a_person_instead_of_being_dropped(self, stack: Stack) -> None:
        on_instagram(stack, 31, 510, "", attributes={"is_unsupported": True})
        record = stack.audit.records[-1]
        assert (record.decision, record.reason) == ("handed_off", "attachment with no text")
        assert stack.chatwoot.conversations[31]["status"] == "open"

    def test_with_text_is_answered_from_the_text(self, stack: Stack) -> None:
        on_instagram(stack, 31, 510, QUESTION, attributes={"is_unsupported": True})
        assert last_decision(stack) == "answered"


class TestAReplyFromTheInstagramApp:
    def test_silences_the_bot(self, stack: Stack) -> None:
        on_instagram(stack, 32, 520, QUESTION)
        assert last_decision(stack) == "answered"
        stack.chatwoot.message(521, 32, "We'll call you", message_type=1, echo=True)
        stack.webhook(echo_payload(32, 521))
        assert last_decision(stack) == "person_replied"
        before = len(stack.chatwoot.writes)
        on_instagram(stack, 32, 522, QUESTION)
        assert last_decision(stack) == "left_for_person"
        assert stack.chatwoot.writes[before:] == []


class TestAnEchoWithNoWords:
    """An echo with no sender and no text is counted as ignored and the bot keeps answering."""

    @pytest.mark.parametrize("attachments", [0, 1])
    def test_does_not_pause_the_bot(self, stack: Stack, attachments: int) -> None:
        stack.chatwoot.conversation(33, channel=INSTAGRAM)
        stack.chatwoot.message(
            530,
            33,
            "",
            message_type=1,
            echo=True,
            attachments=attachments,
            attributes={"image_type": "ig_story_reply"},
        )
        stack.webhook(echo_payload(33, 530, ""))
        assert stack.audit.records == []
        assert stack.client.get("/metrics").json()["webhooks_ignored"] == {
            "an echo with no sender and no text": 1
        }
        on_instagram(stack, 33, 531, QUESTION)
        assert last_decision(stack) == "answered"

    def test_is_ignored_when_something_newer_is_already_in_the_conversation(
        self, stack: Stack
    ) -> None:
        stack.chatwoot.conversation(34, channel=INSTAGRAM)
        stack.chatwoot.message(540, 34, "", message_type=1, echo=True)
        stack.chatwoot.message(541, 34, QUESTION)
        stack.webhook(echo_payload(34, 540, ""))
        assert stack.audit.records == []
        assert stack.client.get("/metrics").json()["webhooks_ignored"] == {
            "an echo with no sender and no text": 1
        }


@pytest.fixture
def held(tmp_path: Path) -> Iterator[Stack]:
    """Draft mode, Chatwoot passing replies on to Meta, and nothing held yet."""
    stack = build_stack(tmp_path, mode="draft")
    stack.chatwoot.records_sends = True
    yield stack
    stack.parts.store.close()


def approve(stack: Stack, conversation_id: int, channel: str, text: str) -> Any:
    """A question held as a draft, then sent from the tab as ``text``."""
    stack.chatwoot.conversation(conversation_id, channel=channel)
    stack.chatwoot.message(600, conversation_id, QUESTION)
    stack.webhook(message_payload(conversation_id, 600, QUESTION))
    session = session_of(stack)
    draft = first_draft(stack, session, conversation_id)
    return send(stack, session, draft, conversation_id=conversation_id, text=text)


class TestALongReply:
    def test_goes_out_on_instagram_in_parts_that_each_fit_in_order(self, held: Stack) -> None:
        response = approve(held, 40, INSTAGRAM, LONG_REPLY)
        assert response.status_code == 200, response.text
        parts = held.chatwoot.public_messages(40)
        assert len(parts) == 2
        assert all(len(part.encode()) <= INSTAGRAM_BYTES for part in parts)
        assert "\n\n".join(parts) == LONG_REPLY, "split between paragraphs, nothing lost"

    def test_goes_out_on_messenger_in_parts_of_at_most_2000_characters(self, held: Stack) -> None:
        text = " ".join(["Opening hours are Tuesday to Saturday."] * 80)
        assert approve(held, 41, "Channel::FacebookPage", text).status_code == 200
        parts = held.chatwoot.public_messages(41)
        assert len(parts) == 2
        assert all(len(part) <= MESSENGER_CHARACTERS for part in parts)
        assert " ".join(parts) == text

    def test_is_one_message_on_the_website_chat(self, held: Stack) -> None:
        assert approve(held, 42, "Channel::WebWidget", LONG_REPLY).status_code == 200
        assert held.chatwoot.public_messages(42) == [LONG_REPLY]

    def test_stops_with_a_note_when_meta_refuses_a_part(self, held: Stack) -> None:
        held.chatwoot.meta_refuses = {1}
        response = approve(held, 43, INSTAGRAM, LONG_REPLY)
        # The draft was sent: retrying would send the first part twice.
        assert response.status_code == 200, response.text
        (only,) = held.chatwoot.public_messages(43)
        assert LONG_REPLY.startswith(only)
        (note,) = [n for n in held.chatwoot.notes(43) if "cut short" in n]
        assert "sent only 0 of the 2 parts" in note
        assert "Meta refused part 1" in note
