"""A WhatsApp inbox (Chatwoot's ``Channel::Whatsapp``, Cloud API), over a fake Chatwoot.

Nothing here talks to Meta: Chatwoot v4.20.3 does that, and the fake stands in
for it with the shapes it gives a WhatsApp conversation
(``Whatsapp::IncomingMessageBaseService``). WhatsApp works like Messenger
(``test_messenger.py``) and has four things of its own:

- Chatwoot writes the text of a message Meta could not render ("This message is
  unavailable.") and of a Flow reply ("Submitted a flow response"); neither is
  a question, so both reach a person;
- a shared location, and a shared contact card (whose text is only the shared
  name), reach a person;
- a reply typed in the WhatsApp Business app (coexistence) arrives as an echo
  and silences the bot like a reply typed in Chatwoot;
- Meta takes at most 4,096 characters per text message, and refuses a reply
  sent more than 24 hours after the customer's last message; a person can still
  send an approved template from Chatwoot, the assistant never does.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from inbox_core.chatwoot.service import CHANNEL_KINDS_BY_TYPE, channel_kind
from tests.chatwoot.conftest import Stack, build_stack, echo_payload, message_payload
from tests.chatwoot.test_tab import first_draft, rejected, send, session_of

WHATSAPP = "Channel::Whatsapp"
QUESTION = "What are your opening hours?"
HOUR = 3600.0
UNAVAILABLE = "This message is unavailable."
FLOW = "Submitted a flow response"
WHATSAPP_LIMIT = 4096


def last_decision(stack: Stack) -> str:
    return str(stack.audit.records[-1].decision)


def on_whatsapp(
    stack: Stack,
    conversation_id: int,
    message_id: int,
    text: str,
    *,
    attachments: int = 0,
    file_type: str = "image",
    attributes: dict[str, Any] | None = None,
) -> Any:
    """The customer writes on WhatsApp; Chatwoot records it and tells the bot."""
    if conversation_id not in stack.chatwoot.conversations:
        stack.chatwoot.conversation(conversation_id, channel=WHATSAPP)
    stack.chatwoot.message(
        message_id,
        conversation_id,
        text,
        attachments=attachments,
        attributes=attributes,
        file_type=file_type,
    )
    payload = message_payload(
        conversation_id,
        message_id,
        text,
        attachments=attachments,
        channel=WHATSAPP,
        file_type=file_type,
    )
    payload["content_attributes"] = dict(attributes or {})
    return stack.webhook(payload)


def handed_to_a_person(stack: Stack, conversation_id: int) -> None:
    record = stack.audit.records[-1]
    assert (record.decision, record.reason) == ("handed_off", "attachment with no text")
    (holding,) = stack.chatwoot.public_messages(conversation_id)
    assert "A volunteer will read your message" in holding
    assert stack.chatwoot.conversations[conversation_id]["status"] == "open"


def test_a_whatsapp_inbox_is_the_whatsapp_channel_kind() -> None:
    assert CHANNEL_KINDS_BY_TYPE[WHATSAPP] == "whatsapp"
    assert channel_kind("Channel::Whatsapp") == "whatsapp"
    assert channel_kind("Channel::TwilioSms") == ""


class TestAQuestion:
    def test_is_answered(self, stack: Stack) -> None:
        on_whatsapp(stack, 50, 800, QUESTION)
        assert last_decision(stack) == "answered"


class TestAMessageMetaCouldNotRender:
    def test_reaches_a_person_not_the_model(self, stack: Stack) -> None:
        on_whatsapp(stack, 51, 810, UNAVAILABLE, attributes={"is_unsupported": True})
        handed_to_a_person(stack, 51)

    def test_is_read_from_the_signed_webhook_when_a_newer_message_exists(
        self, stack: Stack
    ) -> None:
        stack.chatwoot.conversation(51, channel=WHATSAPP)
        stack.chatwoot.message(810, 51, UNAVAILABLE, attributes={"is_unsupported": True})
        stack.chatwoot.message(811, 51, "a newer message")
        payload = message_payload(51, 810, UNAVAILABLE, channel=WHATSAPP)
        payload["content_attributes"] = {"is_unsupported": True}
        stack.webhook(payload)
        handed_to_a_person(stack, 51)


class TestAFlowReply:
    def test_reaches_a_person_with_no_text_for_the_model(self, stack: Stack) -> None:
        on_whatsapp(
            stack,
            52,
            820,
            FLOW,
            attributes={"whatsapp_flow_response": {"name": "intake", "body": "Sent"}},
        )
        handed_to_a_person(stack, 52)
        assert FLOW not in str(stack.chatwoot.writes)


class TestALocationAndAContactCard:
    def test_a_location_reaches_a_person(self, stack: Stack) -> None:
        on_whatsapp(stack, 53, 830, "", attachments=1, file_type="location")
        handed_to_a_person(stack, 53)

    def test_a_contact_card_reaches_a_person_though_chatwoot_gave_it_a_name_as_text(
        self, stack: Stack
    ) -> None:
        on_whatsapp(stack, 54, 840, "Example Neighbour", attachments=1, file_type="contact")
        handed_to_a_person(stack, 54)

    def test_a_photo_with_a_question_is_still_answered(self, stack: Stack) -> None:
        on_whatsapp(stack, 55, 850, QUESTION, attachments=1, file_type="image")
        assert last_decision(stack) == "answered"


class TestAReplyFromTheWhatsAppBusinessApp:
    def test_an_app_echo_silences_the_bot_like_a_reply_typed_in_chatwoot(
        self, stack: Stack
    ) -> None:
        on_whatsapp(stack, 56, 860, QUESTION)
        assert last_decision(stack) == "answered"
        # Whatsapp::IncomingMessageBaseService with outgoing_echo: outgoing, no sender,
        # content_attributes.external_echo.
        stack.chatwoot.message(861, 56, "We'll call you", message_type=1, echo=True)
        payload = echo_payload(56, 861)
        payload["conversation"]["channel"] = WHATSAPP
        stack.webhook(payload)
        assert last_decision(stack) == "person_replied"
        before = len(stack.chatwoot.writes)
        on_whatsapp(stack, 56, 862, QUESTION)
        assert last_decision(stack) == "left_for_person"
        assert stack.chatwoot.writes[before:] == [], "the bot says nothing"

    def test_an_app_echo_with_no_caption_still_silences_the_bot(self, stack: Stack) -> None:
        on_whatsapp(stack, 57, 870, QUESTION)
        stack.chatwoot.message(871, 57, "", message_type=1, echo=True, attachments=1)
        payload = echo_payload(57, 871, "")
        payload["conversation"]["channel"] = WHATSAPP
        stack.webhook(payload)
        assert last_decision(stack) == "person_replied"


@pytest.fixture
def held(tmp_path: Path) -> Iterator[Stack]:
    """Draft mode, Chatwoot passing replies on to Meta, and nothing held yet."""
    stack = build_stack(tmp_path, mode="draft")
    stack.chatwoot.records_sends = True
    yield stack
    stack.parts.store.close()


def approve(stack: Stack, conversation_id: int, text: str) -> Any:
    """A question held as a draft in a WhatsApp conversation, then sent as ``text``."""
    stack.chatwoot.conversation(conversation_id, channel=WHATSAPP)
    stack.chatwoot.message(870, conversation_id, QUESTION)
    stack.webhook(message_payload(conversation_id, 870, QUESTION, channel=WHATSAPP))
    session = session_of(stack)
    draft = first_draft(stack, session, conversation_id)
    return send(stack, session, draft, conversation_id=conversation_id, text=text)


class TestALongReply:
    def test_that_fits_is_one_message_even_past_what_instagram_takes(self, held: Stack) -> None:
        text = " ".join(["Opening hours are Tuesday to Saturday."] * 60)
        assert 2000 < len(text) <= WHATSAPP_LIMIT
        assert approve(held, 58, text).status_code == 200
        assert held.chatwoot.public_messages(58) == [text]


class TestTheReplyWindow:
    def test_a_draft_approved_after_24_hours_is_refused_and_a_person_is_pointed_to_templates(
        self, held: Stack
    ) -> None:
        held.chatwoot.conversation(59, channel=WHATSAPP)
        held.chatwoot.message(880, 59, QUESTION)
        held.webhook(message_payload(59, 880, QUESTION, channel=WHATSAPP))
        held.clock.offset = 25 * HOUR
        session = session_of(held)
        response = send(held, session, first_draft(held, session, 59), conversation_id=59)
        assert response.status_code == 409
        error = response.json()["error"]
        assert error.startswith("WhatsApp only accepts a reply within 24 hours")
        assert "Nothing was sent" in error
        assert "approved template message from Chatwoot" in error
        assert held.chatwoot.public_messages(59) == []
        assert rejected(held) == {"outside the reply window": 1}

    def test_a_draft_approved_inside_24_hours_is_sent(self, held: Stack) -> None:
        held.chatwoot.conversation(59, channel=WHATSAPP)
        held.chatwoot.message(880, 59, QUESTION)
        held.webhook(message_payload(59, 880, QUESTION, channel=WHATSAPP))
        held.clock.offset = 23 * HOUR
        session = session_of(held)
        response = send(held, session, first_draft(held, session, 59), conversation_id=59)
        assert response.status_code == 200, response.text
