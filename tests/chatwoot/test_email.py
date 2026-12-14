"""An email inbox (Chatwoot's ``Channel::Email``), over a fake Chatwoot.

Chatwoot v4.20.3 polls the mailbox (or receives forwarded mail) and records
each email as an incoming message; the agent bot answers it like a chat, and
Chatwoot emails the bot's reply in the thread. Four things differ from the
website chat, and these tests cover each:

- ``content`` holds the whole email, quoted thread and all; the visitor's own
  new words are ``content_attributes.email.text_content.quoted``
  (``MailPresenter#text_content``, ``Message#ensure_processed_message_content``);
- an out-of-office or other automatic reply is only flagged
  (``content_attributes.email.auto_reply``), not dropped, by Chatwoot;
- the question may be only in the subject (``content_attributes.email.subject``);
- Chatwoot renders Liquid (``{{ ... }}``, ``{% ... %}``) in every outgoing
  message before storing and sending it (``Liquidable``,
  ``Messages::MessageBuilder#process_liquid_in_email_body``).
"""

from __future__ import annotations

from typing import Any

import pytest

from inbox_core.channels.email import EmailDetails
from inbox_core.chatwoot.email import escape_liquid, read_email
from tests.chatwoot.conftest import Stack, message_payload

EMAIL = "Channel::Email"
QUESTION = "What are your opening hours?"
# The bot's earlier answer, quoted back under the visitor's reply as mail
# clients do. Its money words would send the message to a person if they were
# read as the visitor's.
QUOTED_THREAD = (
    "\n\nThanks,\nAn\n\n"
    "On Mon, Dec 7, 2026 at 9:00 AM Example Library <hello@example.org> wrote:\n"
    "> Membership costs $5 a year; pay at the desk.\n"
)


def email_attributes(
    *,
    quoted: str | None,
    full: str,
    subject: str = "Re: Opening hours",
    auto_reply: bool = False,
) -> dict[str, Any]:
    """``content_attributes`` as Chatwoot's mailbox stores them (``MailPresenter``)."""
    text_content: dict[str, Any] = {"full": full, "reply": full}
    if quoted is not None:
        text_content["quoted"] = quoted
    return {
        "email": {
            "message_id": "visitor-reply@mail.example.org",
            "in_reply_to": ["hello@example.org"],
            "references": ["first@mail.example.org"],
            "subject": subject,
            "from": ["visitor@example.org"],
            "to": ["hello@example.org"],
            "text_content": text_content,
            "html_content": {},
            "auto_reply": auto_reply,
            "multipart": False,
            "number_of_attachments": 0,
        },
        "cc_email": None,
        "bcc_email": None,
    }


def by_email(
    stack: Stack,
    conversation_id: int,
    message_id: int,
    content: str,
    attributes: dict[str, Any],
) -> Any:
    """Chatwoot records an email in an email inbox and tells the bot."""
    if conversation_id not in stack.chatwoot.conversations:
        stack.chatwoot.conversation(conversation_id, channel=EMAIL)
    stack.chatwoot.message(message_id, conversation_id, content, attributes=attributes)
    payload = message_payload(conversation_id, message_id, content)
    payload["content_attributes"] = attributes
    return stack.webhook(payload)


def record(stack: Stack) -> tuple[str, str]:
    last = stack.audit.records[-1]
    return str(last.decision), str(last.reason)


class TestTheVisitorsOwnWords:
    def test_are_read_without_the_quoted_thread(self, stack: Stack) -> None:
        full = QUESTION + QUOTED_THREAD
        by_email(
            stack, 40, 600, full, email_attributes(quoted=QUESTION + "\n\nThanks,\nAn", full=full)
        )
        assert record(stack)[0] == "answered"
        (answer,) = stack.chatwoot.public_messages(40)
        assert "Saturdays" in answer

    def test_are_read_from_the_signed_webhook_for_an_older_message(self, stack: Stack) -> None:
        # Chatwoot's latest is already a newer message, so the service reads
        # the signed body, which carries the same attributes.
        full = QUESTION + QUOTED_THREAD
        attributes = email_attributes(quoted=QUESTION, full=full)
        stack.chatwoot.conversation(41, channel=EMAIL)
        stack.chatwoot.message(610, 41, full, attributes=attributes)
        stack.chatwoot.message(611, 41, "a newer message")
        payload = message_payload(41, 610, full)
        payload["content_attributes"] = attributes
        stack.webhook(payload)
        assert record(stack)[0] == "answered"

    def test_an_email_with_only_quoted_text_has_nothing_new_to_answer(self, stack: Stack) -> None:
        # The mail trimmer left nothing of the visitor's own: Chatwoot keeps
        # an empty "quoted", which is read as empty, not as the whole thread.
        full = QUOTED_THREAD.strip()
        by_email(stack, 42, 620, full, email_attributes(quoted="", full=full, subject=""))
        assert record(stack) == ("dropped", "empty message")


class TestAnAutomaticReply:
    def test_is_dropped_and_not_answered(self, stack: Stack) -> None:
        text = "I am out of the office until Monday."
        by_email(stack, 43, 630, text, email_attributes(quoted=text, full=text, auto_reply=True))
        assert record(stack) == ("dropped", "auto-submitted message")
        assert stack.chatwoot.public_messages(43) == []
        assert stack.chatwoot.notes(43) == []

    def test_a_person_writing_is_still_answered(self, stack: Stack) -> None:
        by_email(stack, 44, 640, QUESTION, email_attributes(quoted=QUESTION, full=QUESTION))
        assert record(stack)[0] == "answered"


class TestTheSubject:
    def test_a_question_only_in_the_subject_is_not_dropped(self, stack: Stack) -> None:
        by_email(
            stack,
            45,
            650,
            "",
            email_attributes(quoted="", full="", subject="How do I become a member?"),
        )
        decision, reason = record(stack)
        assert (decision, reason) != ("dropped", "empty message")
        assert decision == "answered"
        (answer,) = stack.chatwoot.public_messages(45)
        assert answer


class TestReadEmail:
    def test_a_chat_message_is_not_an_email(self) -> None:
        assert read_email({}) is None
        assert read_email({"email": "not a mapping"}) is None

    def test_reads_the_trimmed_text_subject_and_threading_ids(self) -> None:
        full = QUESTION + QUOTED_THREAD
        found = read_email(email_attributes(quoted=QUESTION, full=full, subject="Hours"))
        assert found is not None
        assert (found.text, found.subject) == (QUESTION, "Hours")
        assert found.details == EmailDetails(
            rfc_message_id="visitor-reply@mail.example.org",
            references=("first@mail.example.org",),
            headers={},
        )

    def test_falls_back_to_the_html_part_as_chatwoot_does(self) -> None:
        attributes = email_attributes(quoted=None, full="")
        attributes["email"]["text_content"] = {}
        attributes["email"]["html_content"] = {"full": "<p>x</p>", "quoted": QUESTION}
        found = read_email(attributes)
        assert found is not None
        assert found.text == QUESTION

    def test_with_neither_part_trimmed_has_no_text_of_its_own(self) -> None:
        attributes = email_attributes(quoted=None, full="")
        attributes["email"]["text_content"] = {}
        found = read_email(attributes)
        assert found is not None
        assert found.text is None

    def test_an_automatic_reply_is_marked_as_rfc_3834_does(self) -> None:
        found = read_email(email_attributes(quoted="away", full="away", auto_reply=True))
        assert found is not None
        assert found.details.headers == {"auto-submitted": "auto-replied"}

    def test_hides_what_the_email_says_from_repr(self) -> None:
        found = read_email(email_attributes(quoted=QUESTION, full=QUESTION, subject="Secret"))
        assert QUESTION not in repr(found)
        assert "Secret" not in repr(found)


class TestLiquid:
    @pytest.mark.parametrize(
        ("text", "escaped"),
        [
            ("No braces here.", "No braces here."),
            ("Hi {{ contact.name }}", 'Hi {{ "{" }}{ contact.name }}'),
            ("{% if x %}y{% endif %}", '{{ "{" }}% if x %}y{{ "{" }}% endif %}'),
            ("{{{", '{{ "{" }}{{ "{" }}{'),
            ("a { b } c", "a { b } c"),
            # Chatwoot never renders inside `code`: it wraps each span in
            # {% raw %} first (Liquidable#modified_liquid_content).
            ("Type `{{ name }}` then {{ x }}", 'Type `{{ name }}` then {{ "{" }}{ x }}'),
        ],
    )
    def test_escapes_every_tag_outside_code(self, text: str, escaped: str) -> None:
        assert escape_liquid(text) == escaped

    def test_a_reply_reaches_chatwoot_escaped(self, stack: Stack) -> None:
        stack.chatwoot.conversation(46, channel=EMAIL)
        stack.parts.api.send_message(46, "Write {{ your name }} on the form.")
        (sent,) = [
            body["content"] for kind, cid, body in stack.chatwoot.writes if kind == "message"
        ]
        assert sent == 'Write {{ "{" }}{ your name }} on the form.'

    def test_a_note_reaches_chatwoot_escaped(self, stack: Stack) -> None:
        stack.chatwoot.conversation(46, channel=EMAIL)
        stack.parts.api.add_private_note(46, "{% comment %}")
        (sent,) = stack.chatwoot.notes(46)
        assert sent == '{{ "{" }}% comment %}'
