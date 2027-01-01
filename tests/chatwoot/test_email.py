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
- machine mail (an automatic reply, a no-reply sender, bulk mail, or what
  triage files as ``automated``) is labelled ``automated`` and resolved, unless a
  person has had the conversation, where a chat's status is left alone;
- Chatwoot renders Liquid (``{{ ... }}``, ``{% ... %}``) in every outgoing
  message before storing and sending it (``Liquidable``,
  ``Messages::MessageBuilder#process_liquid_in_email_body``).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from inbox_core.channels.email import EmailDetails
from inbox_core.chatwoot.email import escape_liquid, read_email
from tests.chatwoot.conftest import (
    Stack,
    build_stack,
    message_payload,
    resolved_payload,
)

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
    sender: str = "visitor@example.org",
    in_reply_to: list[str] | None = None,
    references: list[str] | None = None,
) -> dict[str, Any]:
    """``content_attributes`` as Chatwoot's mailbox stores them (``MailPresenter``).

    A first email carries neither threading header, as a real one does not.
    """
    text_content: dict[str, Any] = {"full": full, "reply": full}
    if quoted is not None:
        text_content["quoted"] = quoted
    return {
        "email": {
            "message_id": "visitor-reply@mail.example.org",
            "in_reply_to": in_reply_to or [],
            "references": references or [],
            "subject": subject,
            "from": [sender],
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
    payload = message_payload(conversation_id, message_id, content, channel=EMAIL)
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


def statuses(stack: Stack, conversation_id: int) -> list[str]:
    return [
        b for kind, cid, b in stack.chatwoot.writes if kind == "status" and cid == conversation_id
    ]


def closed(stack: Stack, conversation_id: int) -> bool:
    """Labelled ``automated`` and resolved, as machine mail is."""
    found = stack.chatwoot.conversations[conversation_id]
    return found["status"] == "resolved" and "automated" in found["labels"]


def processed(stack: Stack) -> dict[str, int]:
    return dict(stack.parts.service.counts["processed"])


AWAY = "I am out of the office until Monday."
NOTIFICATION = "You have 3 new connection requests. View them now."


class TestAnAutomaticReply:
    def test_is_dropped_and_not_answered(self, stack: Stack) -> None:
        by_email(stack, 43, 630, AWAY, email_attributes(quoted=AWAY, full=AWAY, auto_reply=True))
        assert record(stack) == ("dropped", "auto-submitted message")
        assert stack.chatwoot.public_messages(43) == []
        assert stack.chatwoot.notes(43) == []

    def test_a_person_writing_is_still_answered(self, stack: Stack) -> None:
        by_email(stack, 44, 640, QUESTION, email_attributes(quoted=QUESTION, full=QUESTION))
        assert record(stack)[0] == "answered"


class TestMachineMail:
    """Mail no person wrote is labelled ``automated`` and resolved, and asks no model."""

    def test_an_automatic_reply_is_closed(self, stack: Stack) -> None:
        by_email(stack, 70, 700, AWAY, email_attributes(quoted=AWAY, full=AWAY, auto_reply=True))
        assert record(stack) == ("dropped", "auto-submitted message")
        assert closed(stack, 70)
        assert statuses(stack, 70) == ["resolved"]
        assert processed(stack)["machine mail closed"] == 1

    def test_a_no_reply_sender_is_closed_without_a_model_call(self, stack: Stack) -> None:
        attributes = email_attributes(
            quoted=NOTIFICATION,
            full=NOTIFICATION,
            subject="New connection requests",
            sender="notifications-noreply@social.example",
        )
        by_email(stack, 71, 710, NOTIFICATION, attributes)
        last = stack.audit.records[-1]
        assert (last.decision, last.guard, last.reason) == (
            "dropped",
            "email_automated_sender",
            "no-reply sender",
        )
        assert (last.classifier, last.category) == ("", "")
        assert closed(stack, 71)
        assert stack.chatwoot.public_messages(71) == []
        assert stack.chatwoot.notes(71) == []

    @pytest.mark.parametrize(
        "headers",
        [{"List-Unsubscribe": "<https://news.example/leave>"}, {"Precedence": "bulk"}],
    )
    def test_bulk_mail_is_closed(self, stack: Stack, headers: dict[str, str]) -> None:
        attributes = email_attributes(quoted=NOTIFICATION, full=NOTIFICATION)
        attributes["email"]["headers"] = headers
        by_email(stack, 72, 720, NOTIFICATION, attributes)
        assert record(stack)[0] == "dropped"
        assert stack.audit.records[-1].guard == "email_automated_sender"
        assert closed(stack, 72)

    def test_what_triage_skips_is_closed(self, stack: Stack) -> None:
        # No header gives it away; the classifier's skipped category does.
        text = "Automatic reply: I am out of the office"
        by_email(stack, 73, 730, text, email_attributes(quoted=text, full=text))
        assert record(stack)[0] == "skipped"
        assert closed(stack, 73)
        assert stack.chatwoot.public_messages(73) == []

    def test_the_label_is_added_to_the_ones_there(self, stack: Stack) -> None:
        by_email(stack, 74, 740, AWAY, email_attributes(quoted=AWAY, full=AWAY, auto_reply=True))
        assert stack.chatwoot.conversations[74]["labels"] == ["inbox-core", "automated"]

    def test_a_person_writing_is_answered_and_left_open(self, stack: Stack) -> None:
        by_email(stack, 75, 750, QUESTION, email_attributes(quoted=QUESTION, full=QUESTION))
        assert record(stack)[0] == "answered"
        assert statuses(stack, 75) == []
        assert "automated" not in stack.chatwoot.conversations[75]["labels"]

    def test_an_empty_email_is_not_machine_mail(self, stack: Stack) -> None:
        by_email(stack, 76, 760, "", email_attributes(quoted="", full="", subject=""))
        assert record(stack) == ("dropped", "empty message")
        assert statuses(stack, 76) == []
        assert "automated" not in stack.chatwoot.conversations[76]["labels"]

    def test_sent_again_it_is_closed_once(self, stack: Stack) -> None:
        attributes = email_attributes(quoted=AWAY, full=AWAY, auto_reply=True)
        by_email(stack, 77, 770, AWAY, attributes)
        by_email(stack, 77, 770, AWAY, attributes)
        assert record(stack)[0] == "duplicate"
        assert statuses(stack, 77) == ["resolved"]

    def test_a_failed_resolve_still_labels_it_and_is_not_retried(self, stack: Stack) -> None:
        stack.chatwoot.failures["/toggle_status"] = 1
        by_email(stack, 78, 780, AWAY, email_attributes(quoted=AWAY, full=AWAY, auto_reply=True))
        assert [r.decision for r in stack.audit.records] == ["dropped"]
        found = stack.chatwoot.conversations[78]
        assert (found["status"], "automated" in found["labels"]) == ("pending", True)
        assert processed(stack)["machine mail close failed"] == 1
        assert stack.slept == []


def skipping_press(tmp_path: Path) -> Path:
    """The worked example's configuration with ``press`` marked ``skip`` too."""
    from inbox_core.examples.demo import EXAMPLE_DIR

    text = (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
    press = 'name = "press"\nescalates_to = "needs_executive"\n'
    assert press in text
    path = tmp_path / "client-skipping-press.toml"
    path.write_text(text.replace(press, 'name = "press"\nescalates_to = "skip"\n', 1))
    return path


class TestOnlyTheAutomatedCategoryIsMachineMail:
    def test_another_skipped_category_is_left_as_it_is(self, tmp_path: Path) -> None:
        stack = build_stack(tmp_path, env={"INBOX_CORE_CONFIG": str(skipping_press(tmp_path))})
        try:
            text = "I am a journalist and would like an interview."
            by_email(stack, 79, 790, text, email_attributes(quoted=text, full=text))
            last = stack.audit.records[-1]
            assert (last.decision, last.category) == ("skipped", "press")
            assert statuses(stack, 79) == []
            assert stack.chatwoot.conversations[79]["status"] == "pending"
            assert "automated" not in stack.chatwoot.conversations[79]["labels"]
            assert stack.chatwoot.public_messages(79) == []
            assert "machine mail closed" not in processed(stack)
        finally:
            stack.parts.store.close()


SECURITY_ALERT = "A table in your project can be read by anyone with its public key."


class TestASecurityNoticeGoesToAPerson:
    """Machine mail about security or account access is opened, labelled and assigned."""

    def handed_to_a_person(self, stack: Stack, conversation_id: int) -> None:
        found = stack.chatwoot.conversations[conversation_id]
        assert found["status"] == "open"
        assert "handoff" in found["labels"]
        assert "automated" not in found["labels"]
        assert ("assign", conversation_id, 5) in stack.chatwoot.writes
        assert "resolved" not in statuses(stack, conversation_id)
        assert stack.chatwoot.public_messages(conversation_id) == []
        (note,) = stack.chatwoot.notes(conversation_id)
        assert "security or account notice" in note
        assert "machine mail closed" not in processed(stack)

    def test_from_a_no_reply_sender_without_a_model_call(self, stack: Stack) -> None:
        attributes = email_attributes(
            quoted=SECURITY_ALERT,
            full=SECURITY_ALERT,
            subject="Critical security issues in your project",
            sender="security-noreply@platform.example",
        )
        by_email(stack, 100, 1000, SECURITY_ALERT, attributes)
        last = stack.audit.records[-1]
        assert (last.decision, last.guard, last.reason) == (
            "handed_off",
            "email_automated_sender",
            "security or account notice; no-reply sender",
        )
        assert (last.classifier, last.delivery) == ("", "none")
        self.handed_to_a_person(stack, 100)

    def test_an_automatic_one(self, stack: Stack) -> None:
        text = "Someone signed in to your account from a new browser."
        attributes = email_attributes(
            quoted=text, full=text, subject="New sign-in to your account", auto_reply=True
        )
        by_email(stack, 101, 1010, text, attributes)
        assert record(stack) == (
            "handed_off",
            "security or account notice; auto-submitted message",
        )
        self.handed_to_a_person(stack, 101)

    def test_one_triage_skips(self, stack: Stack) -> None:
        # From an ordinary address, so no header gives it away; the classifier skips it.
        text = "Your password was changed. Unsubscribe from these alerts in your settings."
        by_email(
            stack,
            102,
            1020,
            text,
            email_attributes(quoted=text, full=text, subject="Password changed"),
        )
        last = stack.audit.records[-1]
        assert (last.decision, last.reason) == (
            "handed_off",
            "security or account notice; triaged automated",
        )
        assert (last.category, last.tier) == ("other", "needs_admin")
        self.handed_to_a_person(stack, 102)

    def test_in_a_thread_closed_as_machine_mail_the_label_comes_off(self, stack: Stack) -> None:
        by_email(stack, 103, 1030, AWAY, email_attributes(quoted=AWAY, full=AWAY, auto_reply=True))
        assert closed(stack, 103)
        stack.chatwoot.conversations[103]["status"] = "pending"
        attributes = email_attributes(
            quoted=SECURITY_ALERT, full=SECURITY_ALERT, subject="Security alert", auto_reply=True
        )
        by_email(stack, 103, 1031, SECURITY_ALERT, attributes)
        assert record(stack)[0] == "handed_off"
        found = stack.chatwoot.conversations[103]
        assert found["status"] == "open"
        assert "automated" not in found["labels"]

    def test_a_person_writing_about_a_sign_in_is_answered_as_before(self, stack: Stack) -> None:
        by_email(
            stack,
            104,
            1040,
            QUESTION,
            email_attributes(quoted=QUESTION, full=QUESTION, subject="Before I sign in"),
        )
        assert record(stack)[0] == "answered"
        assert len(stack.chatwoot.public_messages(104)) == 1


class TestTheLabelComesOffWhenAPersonWrites:
    """A closed thread that comes back with a real message is no longer machine mail."""

    def closed_then_back(self, stack: Stack, conversation_id: int) -> None:
        attributes = email_attributes(quoted=AWAY, full=AWAY, auto_reply=True)
        by_email(stack, conversation_id, conversation_id * 10, AWAY, attributes)
        assert closed(stack, conversation_id)
        # Message#reopen_resolved_conversation puts it back in the bot's queue.
        stack.chatwoot.conversations[conversation_id]["status"] = "pending"

    def test_an_answered_message(self, stack: Stack) -> None:
        self.closed_then_back(stack, 92)
        by_email(stack, 92, 921, QUESTION, email_attributes(quoted=QUESTION, full=QUESTION))
        assert record(stack)[0] == "answered"
        assert stack.chatwoot.conversations[92]["labels"] == ["inbox-core"]
        assert stack.chatwoot.conversations[92]["status"] == "pending"

    def test_a_handed_off_message(self, stack: Stack) -> None:
        self.closed_then_back(stack, 93)
        damage = "The drill I borrowed stopped working and burned my hand"
        by_email(stack, 93, 931, damage, email_attributes(quoted=damage, full=damage))
        assert record(stack)[0] == "handed_off"
        labels = stack.chatwoot.conversations[93]["labels"]
        assert "automated" not in labels
        assert "handoff" in labels

    def test_more_machine_mail_keeps_it(self, stack: Stack) -> None:
        self.closed_then_back(stack, 94)
        attributes = email_attributes(quoted=AWAY, full=AWAY, auto_reply=True)
        by_email(stack, 94, 941, AWAY, attributes)
        assert closed(stack, 94)

    def test_the_same_machine_mail_delivered_again_keeps_it(self, stack: Stack) -> None:
        attributes = email_attributes(quoted=AWAY, full=AWAY, auto_reply=True)
        by_email(stack, 96, 960, AWAY, attributes)
        assert closed(stack, 96)
        by_email(stack, 96, 960, AWAY, attributes)
        assert record(stack)[0] == "duplicate"
        assert closed(stack, 96)

    def test_a_message_the_service_could_not_process(self, stack: Stack) -> None:
        self.closed_then_back(stack, 97)

        def down(*args: object, **kwargs: object) -> object:
            raise ConnectionError("database unavailable")

        stack.parts.store.is_handled = down  # type: ignore[method-assign,assignment]
        by_email(stack, 97, 971, QUESTION, email_attributes(quoted=QUESTION, full=QUESTION))
        assert processed(stack)["fallback"] == 1
        labels = stack.chatwoot.conversations[97]["labels"]
        assert "automated" not in labels
        assert {"handoff", "inbox-core-unavailable"} <= set(labels)
        assert stack.chatwoot.conversations[97]["status"] == "open"

    def test_a_failed_removal_is_counted_and_changes_nothing_else(self, stack: Stack) -> None:
        self.closed_then_back(stack, 95)
        stack.chatwoot.failures["/labels"] = 1
        by_email(stack, 95, 951, QUESTION, email_attributes(quoted=QUESTION, full=QUESTION))
        assert [r.decision for r in stack.audit.records] == ["dropped", "answered"]
        assert "automated" in stack.chatwoot.conversations[95]["labels"]
        assert processed(stack)["machine mail label removal failed"] == 1
        assert stack.slept == []


class TestNeverClosedOnceAPersonHadIt:
    def auto_reply(self, stack: Stack, conversation_id: int, message_id: int) -> None:
        attributes = email_attributes(quoted=AWAY, full=AWAY, auto_reply=True)
        by_email(stack, conversation_id, message_id, AWAY, attributes)

    def test_a_handed_off_conversation(self, stack: Stack) -> None:
        damage = "The drill I borrowed stopped working and burned my hand"
        by_email(stack, 80, 800, damage, email_attributes(quoted=damage, full=damage))
        assert record(stack)[0] == "handed_off"
        assert stack.parts.pipeline.a_person_had_it("chatwoot", "80")
        assert not stack.parts.pipeline.a_person_had_it("chatwoot", "8080")
        self.auto_reply(stack, 80, 801)
        assert record(stack)[0] == "left_for_person"
        assert stack.chatwoot.conversations[80]["status"] == "open"
        assert "resolved" not in statuses(stack, 80)
        assert "automated" not in stack.chatwoot.conversations[80]["labels"]

    def test_one_handed_off_before_and_given_back(self, stack: Stack) -> None:
        damage = "The drill I borrowed stopped working and burned my hand"
        by_email(stack, 81, 810, damage, email_attributes(quoted=damage, full=damage))
        # Resolved in the dashboard, then the next mail puts it back in the
        # bot's queue (Message#reopen_resolved_conversation).
        stack.chatwoot.conversations[81]["status"] = "resolved"
        stack.webhook(resolved_payload(81))
        assert not stack.parts.pipeline.is_paused("chatwoot", "81")
        stack.chatwoot.conversations[81]["status"] = "pending"
        self.auto_reply(stack, 81, 811)
        assert record(stack)[0] == "dropped"
        assert stack.chatwoot.conversations[81]["status"] == "pending"
        assert "automated" not in stack.chatwoot.conversations[81]["labels"]
        assert processed(stack)["machine mail kept: a person had it"] == 1

    def test_one_a_person_replied_in(self, stack: Stack) -> None:
        by_email(stack, 82, 820, QUESTION, email_attributes(quoted=QUESTION, full=QUESTION))
        stack.chatwoot.message(821, 82, "Hello from a person", message_type=1, sender_type="User")
        stack.webhook(message_payload(82, 821, "x", message_type="outgoing", sender_type="user"))
        assert stack.parts.pipeline.is_paused("chatwoot", "82")
        # Resolved, given back to the bot, then an out-of-office reply to the
        # person's answer: only Chatwoot still knows a person replied.
        stack.chatwoot.conversations[82]["status"] = "resolved"
        stack.webhook(resolved_payload(82))
        stack.chatwoot.conversations[82]["status"] = "pending"
        assert not stack.parts.pipeline.a_person_had_it("chatwoot", "82")
        self.auto_reply(stack, 82, 822)
        assert record(stack)[0] == "dropped"
        assert stack.chatwoot.conversations[82]["status"] == "pending"
        assert "automated" not in stack.chatwoot.conversations[82]["labels"]

    def test_one_a_person_opened(self, stack: Stack) -> None:
        stack.chatwoot.conversation(83, channel=EMAIL)
        stack.chatwoot.conversations[83]["status"] = "open"
        self.auto_reply(stack, 83, 830)
        assert record(stack)[0] == "dropped"
        assert statuses(stack, 83) == []
        assert "automated" not in stack.chatwoot.conversations[83]["labels"]

    def test_one_labelled_for_a_person(self, stack: Stack) -> None:
        stack.chatwoot.conversation(84, channel=EMAIL)
        stack.chatwoot.conversations[84]["labels"] = ["inbox-core-unavailable"]
        self.auto_reply(stack, 84, 840)
        assert statuses(stack, 84) == []

    def test_one_with_a_draft_a_person_sent(self, draft_stack: Stack) -> None:
        stack = draft_stack
        by_email(stack, 85, 850, QUESTION, email_attributes(quoted=QUESTION, full=QUESTION))
        assert record(stack)[0] == "answer_held"
        found = stack.parts.store.find_conversation("chatwoot", "85")
        assert found is not None
        (draft,) = stack.parts.pipeline.drafts.pending(found.id)
        # Sent with the bot's token: Chatwoot does not count it as a person's reply.
        stack.parts.pipeline.drafts.send(draft.id, reviewer="chatwoot-agent:5")
        assert stack.chatwoot.conversations[85]["first_reply_created_at"] == 0
        stack.chatwoot.conversations[85].update(status="pending", labels=["inbox-core"])
        self.auto_reply(stack, 85, 851)
        assert record(stack)[0] == "dropped"
        assert stack.parts.pipeline.a_person_had_it("chatwoot", "85")
        assert stack.chatwoot.conversations[85]["status"] == "pending"
        assert "automated" not in stack.chatwoot.conversations[85]["labels"]


class TestOtherChannelsKeepTheirStatus:
    @pytest.mark.parametrize(
        "channel", ["Channel::WebWidget", "Channel::FacebookPage", "Channel::Instagram"]
    )
    def test_a_skipped_message_is_not_resolved(self, stack: Stack, channel: str) -> None:
        stack.chatwoot.conversation(90, channel=channel)
        stack.visitor_says(90, 900, "Automatic reply: I am out of the office")
        assert record(stack)[0] == "skipped"
        assert statuses(stack, 90) == []
        assert stack.chatwoot.conversations[90]["status"] == "pending"
        assert "automated" not in stack.chatwoot.conversations[90]["labels"]
        assert "machine mail closed" not in processed(stack)

    def test_email_attributes_on_another_channel_change_nothing(self, stack: Stack) -> None:
        # Only the inbox's channel, as Chatwoot reports it, makes a message email.
        stack.chatwoot.conversation(91, channel="Channel::WebWidget")
        attributes = email_attributes(quoted=AWAY, full=AWAY, auto_reply=True)
        stack.chatwoot.message(910, 91, AWAY, attributes=attributes)
        payload = message_payload(91, 910, AWAY)
        payload["content_attributes"] = attributes
        stack.webhook(payload)
        assert record(stack)[0] == "dropped"
        assert statuses(stack, 91) == []


class TestNoHoldingMessageForAReply:
    """A reply to earlier mail, or one in a thread a person answered, is handed off quietly."""

    DAMAGE = "The drill I borrowed stopped working and burned my hand"

    def handed_off(self, stack: Stack, conversation_id: int, attributes: dict[str, Any]) -> None:
        by_email(stack, conversation_id, conversation_id * 10, self.DAMAGE, attributes)
        assert record(stack)[0] == "handed_off"

    def test_a_first_email_still_gets_the_holding_message(self, stack: Stack) -> None:
        self.handed_off(stack, 90, email_attributes(quoted=self.DAMAGE, full=self.DAMAGE))
        assert len(stack.chatwoot.public_messages(90)) == 1

    @pytest.mark.parametrize(
        ("in_reply_to", "references"), [(["a@m.example"], []), ([], ["a@m.example"])]
    )
    def test_a_threaded_email_gets_the_hand_off_and_note_but_no_holding_message(
        self, stack: Stack, in_reply_to: list[str], references: list[str]
    ) -> None:
        self.handed_off(
            stack,
            91,
            email_attributes(
                quoted=self.DAMAGE,
                full=self.DAMAGE,
                in_reply_to=in_reply_to,
                references=references,
            ),
        )
        assert stack.chatwoot.public_messages(91) == []
        assert stack.chatwoot.conversations[91]["status"] == "open"
        assert stack.chatwoot.notes(91)

    def test_a_thread_a_person_answered_gets_no_holding_message(self, stack: Stack) -> None:
        by_email(stack, 92, 920, QUESTION, email_attributes(quoted=QUESTION, full=QUESTION))
        stack.chatwoot.message(921, 92, "Hello from a person", message_type=1, sender_type="User")
        stack.webhook(message_payload(92, 921, "x", message_type="outgoing", sender_type="user"))
        stack.chatwoot.conversations[92]["status"] = "resolved"
        stack.webhook(resolved_payload(92))
        stack.chatwoot.conversations[92]["status"] = "pending"
        before = len(stack.chatwoot.public_messages(92))
        self.handed_off_again(stack)
        assert len(stack.chatwoot.public_messages(92)) == before

    def handed_off_again(self, stack: Stack) -> None:
        by_email(
            stack, 92, 922, self.DAMAGE, email_attributes(quoted=self.DAMAGE, full=self.DAMAGE)
        )
        assert record(stack)[0] == "handed_off"

    def test_another_channel_keeps_its_holding_message(self, stack: Stack) -> None:
        stack.chatwoot.conversation(93)
        stack.chatwoot.message(930, 93, self.DAMAGE)
        payload = message_payload(93, 930, self.DAMAGE)
        payload["content_attributes"] = email_attributes(
            quoted=self.DAMAGE, full=self.DAMAGE, in_reply_to=["a@m.example"]
        )
        stack.webhook(payload)
        assert record(stack)[0] == "handed_off"
        assert len(stack.chatwoot.public_messages(93)) == 1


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
        found = read_email(
            email_attributes(
                quoted=QUESTION,
                full=full,
                subject="Hours",
                in_reply_to=["hello@example.org"],
                references=["first@mail.example.org"],
            )
        )
        assert found is not None
        assert (found.text, found.subject) == (QUESTION, "Hours")
        assert found.details == EmailDetails(
            rfc_message_id="visitor-reply@mail.example.org",
            references=("first@mail.example.org",),
            in_reply_to=("hello@example.org",),
            headers={"from": "visitor@example.org"},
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
        assert found.details.headers["auto-submitted"] == "auto-replied"

    def test_records_every_sender_address(self) -> None:
        attributes = email_attributes(quoted="x", full="x")
        attributes["email"]["from"] = ["a@example.org", " b@example.org "]
        found = read_email(attributes)
        assert found is not None
        assert found.details.headers["from"] == "a@example.org, b@example.org"

    def test_copies_only_the_list_headers_chatwoot_may_keep(self) -> None:
        # Chatwoot v4.20.3 keeps only X-Original-From, X-Original-Sender and
        # X-Forwarded-For (MailPresenter#headers_data); List-Unsubscribe and
        # Precedence are read should a later version keep them.
        attributes = email_attributes(quoted="x", full="x")
        attributes["email"]["headers"] = {
            "List-Unsubscribe": "<mailto:leave@lists.example.org>",
            "precedence": "bulk",
            "x-original-from": "someone@example.org",
            "x-forwarded-for": "hello@example.org",
        }
        found = read_email(attributes)
        assert found is not None
        assert found.details.headers == {
            "from": "visitor@example.org",
            "list-unsubscribe": "<mailto:leave@lists.example.org>",
            "precedence": "bulk",
        }

    def test_odd_headers_are_ignored(self) -> None:
        attributes = email_attributes(quoted="x", full="x")
        attributes["email"]["from"] = "visitor@example.org"
        attributes["email"]["headers"] = ["not", "a", "mapping"]
        found = read_email(attributes)
        assert found is not None
        assert found.details.headers == {"from": "visitor@example.org"}
        attributes["email"]["headers"] = {"precedence": ["bulk"]}
        attributes["email"]["from"] = None
        found = read_email(attributes)
        assert found is not None
        assert found.details.headers == {}

    def test_the_sender_is_hidden_from_repr(self) -> None:
        found = read_email(email_attributes(quoted="x", full="x"))
        assert "visitor@example.org" not in repr(found)

    def test_hides_what_the_email_says_from_repr(self) -> None:
        found = read_email(email_attributes(quoted=QUESTION, full=QUESTION, subject="Secret"))
        assert QUESTION not in repr(found)
        assert "Secret" not in repr(found)


# What Chatwoot's Liquid rendering does to a message, for the only output tags
# a safe message may hold: ones that print a quoted string. Liquidable first
# wraps each `code` span in {% raw %}...{% endraw %}; Liquid's tokenizer
# (Liquid::Tokenizer: `{%.*?%}|{{.*?}}?` or a bare `{{` / `{%`) then splits the
# whole text into text and tags, and a raw block keeps every token up to the
# one ending in {% endraw %} as text. Any other tag would make Chatwoot
# substitute or run something, or fail to parse, so it fails the test.
_CODE_SPAN = re.compile(r"`(.*?)`", re.DOTALL)
_LIQUID_TOKEN = re.compile(r"(\{%.*?%\}|\{\{.*?\}\}?|\{\{|\{%)", re.DOTALL)
_RAW = re.compile(r"\{%-?\s*raw\s*-?%\}")
_ENDRAW = re.compile(r"(.*)\{%-?\s*endraw\s*-?%\}", re.DOTALL)
_PRINTS_A_STRING = re.compile(r"""\{\{\s*(?:"([^"]*)"|'([^']*)')\s*\}\}""")


def chatwoot_renders(text: str) -> str:
    wrapped = _CODE_SPAN.sub(r"{% raw %}`\1`{% endraw %}", text)
    out: list[str] = []
    raw: list[str] | None = None
    for i, token in enumerate(_LIQUID_TOKEN.split(wrapped)):
        if raw is not None:
            end = _ENDRAW.fullmatch(token)
            if end:
                out += [*raw, end.group(1)]
                raw = None
            else:
                raw.append(token)
        elif i % 2 == 0:
            out.append(token)
        elif _RAW.fullmatch(token):
            raw = []
        else:
            printed = _PRINTS_A_STRING.fullmatch(token)
            assert printed, f"Liquid would interpret {token!r}"
            out.append(printed.group(1) if printed.group(1) is not None else printed.group(2))
    assert raw is None, "a raw block Liquid cannot close"
    return "".join(out)


class TestLiquid:
    @pytest.mark.parametrize(
        "text",
        [
            "No braces here.",
            "Hi {{ contact.name }}",
            "{% if x %}y{% endif %}",
            "{{{",
            "{%%}}",
            "a { b } c",
            "Type `{{ name }}` then {{ x }}",
            "`{% raw %}` and {{ '}' }}",
            "{{ a }} {`x`",
            "{`x`",
            "%{`x`}",
            "{\n`x`",
        ],
    )
    def test_chatwoot_renders_the_escaped_text_back_to_itself(self, text: str) -> None:
        assert chatwoot_renders(escape_liquid(text)) == text

    @pytest.mark.parametrize("text", ["No braces here.", "a { b } c", "Type `{{ name }}`."])
    def test_text_liquid_leaves_alone_is_unchanged(self, text: str) -> None:
        assert escape_liquid(text) == text

    def test_a_reply_reaches_chatwoot_escaped(self, stack: Stack) -> None:
        stack.chatwoot.conversation(46, channel=EMAIL)
        stack.parts.api.send_message(46, "Write {{ your name }} on the form.")
        (sent,) = [
            body["content"] for kind, cid, body in stack.chatwoot.writes if kind == "message"
        ]
        assert chatwoot_renders(sent) == "Write {{ your name }} on the form."

    def test_a_note_reaches_chatwoot_escaped(self, stack: Stack) -> None:
        stack.chatwoot.conversation(46, channel=EMAIL)
        stack.parts.api.add_private_note(46, "{% comment %}")
        (sent,) = stack.chatwoot.notes(46)
        assert chatwoot_renders(sent) == "{% comment %}"
