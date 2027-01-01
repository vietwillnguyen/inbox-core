"""An email inbox against the real local stack, with no mail sent or received.

The demo's email inbox is a Gmail mailbox that Chatwoot reads over IMAP and
answers through Gmail's SMTP, signed in with Google. Here the mailbox is the
only part replaced: each test hands a raw email to ``Imap::ImapMailbox#process``,
the step Chatwoot v4.20.3 runs on every message it fetches from the mailbox,
in a ``rails runner`` process. Chatwoot then records the message as it would
a fetched one, tells the inbox-core service, and records the service's reply.

The inbox is a plain ``Channel::Email`` with no IMAP, no SMTP and no Google
sign-in, and the stack sets no ``SMTP_ADDRESS``, so Chatwoot has nowhere to
send a reply (``ConversationReplyMailer#email_reply``): nothing leaves the
machine. What only a live mailbox can show: Google's sign-in, the polling, and
that Gmail delivers the reply in the thread (docs/chatwoot.md, "Email").
"""

from __future__ import annotations

import base64
import json
import uuid
from typing import Any

import pytest

from inbox_core.chatwoot.email import escape_liquid
from tests.e2e.stack import Agent, audit_for, quiet_for, rails, read_env, stack, until

MODE = "auto"
pytestmark = pytest.mark.usefixtures("mode")

MAILBOX = "hello@brambleford-tools.example"
QUESTION = "What are your opening hours?"
# The library's earlier answer, quoted back under the visitor's reply as mail
# clients do. Its money words would send the message to a person if they were
# read as the visitor's.
QUOTED = (
    "On Mon, Dec 7, 2026 at 9:00 AM Brambleford Tool Library\n"
    "<hello@brambleford-tools.example> wrote:\n"
    "> Membership costs $5 a year; pay at the desk.\n"
)


def ruby_json(script: str) -> Any:
    """The last line ``script`` prints, read as JSON (Chatwoot logs before it)."""
    return json.loads(rails(script).strip().splitlines()[-1])


@pytest.fixture(scope="module")
def inbox(account: int) -> int:
    """An email inbox, answered by the bot because the seed attaches it to every one."""
    inbox_id = int(
        ruby_json(f"""
account = Account.find({account})
channel = Channel::Email.find_by(account: account, email: '{MAILBOX}') ||
          Channel::Email.create!(account: account, email: '{MAILBOX}')
inbox = channel.inbox || Inbox.create!(account: account, name: 'Email', channel: channel)
puts({{ id: inbox.id }}.to_json)
""")["id"]
    )
    stack("seed")
    assert str(inbox_id) in read_env("tokens.env")["CHATWOOT_EMAIL_INBOX_IDS"].split(",")
    attached = ruby_json(
        f"puts({{ bot: AgentBotInbox.find_by(inbox_id: {inbox_id})&.active? }}.to_json)"
    )
    assert attached == {"bot": True}
    return inbox_id


def deliver(
    inbox_id: int,
    *,
    subject: str,
    body: str,
    headers: str = "",
    sender: str = "",
    in_reply_to: str = "",
) -> dict[str, Any]:
    """Chatwoot reads one email from the mailbox; its conversation and the stored message.

    ``sender`` is the From address (a new visitor's by default); ``in_reply_to``
    is an earlier email's ``message_id``, which Chatwoot threads it under.
    """
    message_id = f"{uuid.uuid4().hex}@mail.example.org"
    sender = sender or f"visitor-{uuid.uuid4().hex[:8]}@example.org"
    if in_reply_to:
        headers = f"In-Reply-To: <{in_reply_to}>\r\n{headers}"
    raw = (
        f"From: An Visitor <{sender}>\r\n"
        f"To: {MAILBOX}\r\n"
        f"Subject: {subject}\r\n"
        f"Message-ID: <{message_id}>\r\n"
        "Date: Mon, 14 Dec 2026 09:00:00 +0000\r\n"
        "MIME-Version: 1.0\r\n"
        "Content-Type: text/plain; charset=UTF-8\r\n"
        f"{headers}"
        "\r\n"
        f"{body.replace(chr(10), chr(13) + chr(10))}"
    )
    encoded = base64.b64encode(raw.encode()).decode()
    found: dict[str, Any] = ruby_json(f"""
channel = Inbox.find({inbox_id}).channel
Imap::ImapMailbox.new.process(Mail.new(Base64.decode64('{encoded}')), channel)
message = channel.inbox.messages.find_by!(source_id: '{message_id}')
puts({{ conversation: message.conversation.display_id, content: message.content,
        processed: message.processed_message_content,
        auto_reply: message.content_attributes.dig('email', 'auto_reply') }}.to_json)
""")
    found["message_id"] = message_id
    return found


def closed_as_machine_mail(admin: Agent, conversation_id: int) -> bool:
    found = admin.conversation(conversation_id)
    return found["status"] == "resolved" and "automated" in found["labels"]


def surveys(admin: Agent, conversation_id: int) -> list[dict[str, Any]]:
    return [m for m in admin.messages(conversation_id) if m.get("content_type") == "input_csat"]


def public_replies(admin: Agent, conversation_id: int) -> list[str]:
    return [
        str(m.get("content") or "")
        for m in admin.messages(conversation_id)
        if m["message_type"] == 1 and not m["private"]
    ]


def test_a_reply_is_answered_from_the_visitors_words_not_the_quoted_thread(
    inbox: int, admin: Agent
) -> None:
    stored = deliver(
        inbox, subject="Re: Opening hours", body=f"{QUESTION}\n\nThanks,\nAn\n\n{QUOTED}"
    )
    # Chatwoot keeps the whole email as the content, quoted thread and all.
    assert "$5 a year" in stored["content"]
    assert "$5 a year" not in stored["processed"]
    conversation_id = stored["conversation"]
    record = until(lambda: audit_for(conversation_id), timeout=30)[-1]
    assert record["decision"] == "answered"
    (answer,) = until(lambda: public_replies(admin, conversation_id), timeout=30)
    assert "Wednesdays from 5pm to 8pm" in answer


def test_an_automatic_reply_is_not_answered(inbox: int, admin: Agent) -> None:
    stored = deliver(
        inbox,
        subject="Automatic reply: Opening hours",
        body="I am out of the office until Monday.",
        headers="Auto-Submitted: auto-replied\r\n",
    )
    assert stored["auto_reply"] is True
    conversation_id = stored["conversation"]
    record = until(lambda: audit_for(conversation_id), timeout=30)[-1]
    assert (record["decision"], record["reason"]) == ("dropped", "auto-submitted message")
    assert until(lambda: closed_as_machine_mail(admin, conversation_id), timeout=30)
    quiet_for(lambda: bool(public_replies(admin, conversation_id)), 3)
    assert surveys(admin, conversation_id) == []


def test_mail_from_a_no_reply_address_is_closed_without_a_model_call(
    inbox: int, admin: Agent
) -> None:
    stored = deliver(
        inbox,
        subject="You have 3 new connection requests",
        body="See who wants to connect with you.",
        sender="notifications-noreply@social.example",
    )
    conversation_id = stored["conversation"]
    record = until(lambda: audit_for(conversation_id), timeout=30)[-1]
    assert (record["decision"], record["guard"], record["reason"]) == (
        "dropped",
        "email_automated_sender",
        "no-reply sender",
    )
    assert record["classifier"] == ""
    assert until(lambda: closed_as_machine_mail(admin, conversation_id), timeout=30)
    assert public_replies(admin, conversation_id) == []
    assert surveys(admin, conversation_id) == []


def test_what_triage_skips_is_closed(inbox: int, admin: Agent) -> None:
    stored = deliver(
        inbox,
        subject="Your receipt",
        body="Automatic reply: I am out of the office",
    )
    conversation_id = stored["conversation"]
    record = until(lambda: audit_for(conversation_id), timeout=30)[-1]
    assert record["decision"] == "skipped"
    assert until(lambda: closed_as_machine_mail(admin, conversation_id), timeout=30)
    assert public_replies(admin, conversation_id) == []


def test_a_security_notice_from_a_no_reply_address_goes_to_a_person(
    inbox: int, admin: Agent, tokens: dict[str, str]
) -> None:
    stored = deliver(
        inbox,
        subject="Critical security issues in your project",
        body="A table in your project can be read by anyone with its public key.",
        sender="security-noreply@platform.example",
    )
    conversation_id = stored["conversation"]
    record = until(lambda: audit_for(conversation_id), timeout=30)[-1]
    assert (record["decision"], record["guard"], record["reason"]) == (
        "handed_off",
        "email_automated_sender",
        "security or account notice; no-reply sender",
    )
    assert (record["classifier"], record["delivery"]) == ("", "none")

    def assigned() -> dict[str, Any] | None:
        found = admin.conversation(conversation_id)
        return found if found["meta"].get("assignee") else None

    found = until(assigned, timeout=30)
    assert found["status"] == "open"
    assert "handoff" in found["labels"]
    assert "automated" not in found["labels"]
    assert int(found["meta"]["assignee"]["id"]) == int(tokens["CHATWOOT_AGENT_USER_ID"])
    notes = [str(m.get("content") or "") for m in admin.messages(conversation_id) if m["private"]]
    assert any("security or account notice" in note for note in notes)
    quiet_for(lambda: bool(public_replies(admin, conversation_id)), 3)
    assert admin.conversation(conversation_id)["status"] == "open"


def test_a_thread_a_person_replied_in_is_never_closed(inbox: int, admin: Agent) -> None:
    sender = f"visitor-{uuid.uuid4().hex[:8]}@example.org"
    first = deliver(inbox, subject="Opening hours", body=QUESTION, sender=sender)
    conversation_id = first["conversation"]
    until(lambda: audit_for(conversation_id), timeout=30)
    admin.reply(conversation_id, "Hello, a person here: we open at nine.")
    until(lambda: admin.conversation(conversation_id)["status"] == "open", timeout=30)
    # Resolved by the person, it is the bot's again; then an out-of-office
    # reply to the person's answer lands in the same thread.
    resolved = admin.call(
        "POST", f"/conversations/{conversation_id}/toggle_status", {"status": "resolved"}
    )
    resolved.raise_for_status()
    away = deliver(
        inbox,
        subject="Automatic reply: Opening hours",
        body="I am out of the office until Monday.",
        headers="Auto-Submitted: auto-replied\r\n",
        sender=sender,
        in_reply_to=first["message_id"],
    )
    assert away["conversation"] == conversation_id
    record = until(
        lambda: [r for r in audit_for(conversation_id) if r["decision"] == "dropped"], timeout=30
    )[-1]
    assert record["reason"] == "auto-submitted message"
    quiet_for(lambda: closed_as_machine_mail(admin, conversation_id), 4)
    assert admin.conversation(conversation_id)["status"] == "pending"


def test_the_seed_keeps_the_satisfaction_survey_off(inbox: int) -> None:
    rails(f"Inbox.find({inbox}).update!(csat_survey_enabled: true)")
    stack("seed")
    found = ruby_json(f"puts({{ csat: Inbox.find({inbox}).csat_survey_enabled }}.to_json)")
    assert found == {"csat": False}


def test_a_question_only_in_the_subject_is_answered(inbox: int, admin: Agent) -> None:
    stored = deliver(inbox, subject="How do I become a member?", body="")
    conversation_id = stored["conversation"]
    record = until(lambda: audit_for(conversation_id), timeout=30)[-1]
    assert record["decision"] == "answered"
    assert until(lambda: public_replies(admin, conversation_id), timeout=30)


def test_a_reply_with_liquid_is_sent_as_written(
    inbox: int, admin: Agent, tokens: dict[str, str], account: int
) -> None:
    conversation_id = deliver(inbox, subject="Forms", body="Which form do I fill in?")[
        "conversation"
    ]
    until(lambda: audit_for(conversation_id), timeout=30)
    text = "Write {{ contact.name }} at the top. {% if x %}Thanks{% endif %}"
    # Posted as Chatwoot's API takes it, Chatwoot renders the Liquid itself.
    admin.reply(conversation_id, text)
    # Escaped as the connection posts every message, it arrives as written,
    # in the email too, a "{" before the {% raw %} Chatwoot wraps a code span
    # in included.
    written = f"{text} Or {{`x`"
    Agent(tokens["CHATWOOT_BOT_TOKEN"], account).reply(conversation_id, escape_liquid(written))

    def outgoing() -> list[dict[str, Any]] | None:
        found = [
            m
            for m in admin.messages(conversation_id)
            if m["message_type"] == 1 and not m["private"] and "at the top" in (m["content"] or "")
        ]
        return found if len(found) == 2 else None

    raw, escaped = until(outgoing, timeout=30)
    assert raw["content"] != text
    assert "{{" not in raw["content"]
    assert escaped["content"] == written
    email = escaped["content_attributes"]["email"]
    assert email["text_content"]["full"] == written
    assert "{{ contact.name }}" in email["html_content"]["full"]


def test_the_fallback_rule_never_emails_the_holding_message(inbox: int, admin: Agent) -> None:
    # The seed's "inbox-core unavailable" rule is for the website chat only:
    # in an email inbox an unlabelled conversation is also opened by imported
    # mail, a reopened thread or a person, and the rule would email a real
    # sender (docs/chatwoot.md, "When the service is down").
    stack("stop-service")
    try:
        conversation_id = deliver(inbox, subject="Opening hours", body=QUESTION)["conversation"]

        def opened_by_chatwoot() -> bool:
            activity = [
                str(m.get("content") or "")
                for m in admin.messages(conversation_id)
                if m["message_type"] == 2
            ]
            return any("error with the agent bot" in a for a in activity)

        until(opened_by_chatwoot, timeout=60)
        assert admin.conversation(conversation_id)["status"] == "open"
        # Give the rule time to misfire if it were going to.
        quiet_for(lambda: bool(public_replies(admin, conversation_id)), 6)
        assert "inbox-core-unavailable" not in admin.conversation(conversation_id)["labels"]
    finally:
        stack("start-service")
