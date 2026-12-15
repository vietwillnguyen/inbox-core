"""A delivery mode per channel and per inbox in one running stack.

The service runs with ``stack.sh mode auto email=draft``: auto for every
channel, draft for email. A visitor on the website chat is answered at once
while an email to the stack's email inbox (handed to Chatwoot's own
``Imap::ImapMailbox`` as in ``test_11_email``, nothing sent or received) is
held as a draft; each audit record, staff note and the draft tab say which
mode applied and where it was set. An inbox's own mode then comes before its
channel's.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest

from tests.e2e.stack import Agent, Visitor, audit_for, quiet_for, stack, tab, until
from tests.e2e.test_11_email import MAILBOX, deliver, public_replies, ruby_json

QUESTION = "What are your opening hours?"


@pytest.fixture(scope="module")
def email_inbox(account: int) -> int:
    """The stack's email inbox, answered by the bot because the seed attaches it."""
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
    return inbox_id


@pytest.fixture(scope="module")
def web_auto_email_draft(tokens: dict[str, str], email_inbox: int) -> Iterator[None]:
    stack("mode", "auto", "email=draft")
    yield
    # Every other module sets its own mode; this leaves no channel's behind.
    stack("mode", "auto")


@pytest.fixture(scope="module")
def session(web_auto_email_draft: None, tokens: dict[str, str]) -> str:
    # The administrator sees every inbox; one sign-in for the module.
    response = tab("POST", "/tab/session", body={"chatwoot_token": tokens["CHATWOOT_ADMIN_TOKEN"]})
    assert response.status_code == 200, response.json().get("error")
    found: str = response.json()["session_token"]
    return found


def last_record(conversation_id: int) -> dict[str, Any]:
    return until(lambda: audit_for(conversation_id), timeout=30)[-1]


def notes(admin: Agent, conversation_id: int) -> list[str]:
    return [str(m["content"]) for m in admin.messages(conversation_id) if m["private"]]


def drafts(session: str, conversation_id: int) -> dict[str, Any]:
    response = tab("GET", f"/tab/conversations/{conversation_id}/drafts", session=session)
    assert response.status_code == 200, response.text
    listed: dict[str, Any] = response.json()
    return listed


def test_the_website_chat_answers_while_the_email_inbox_holds_a_draft(
    web_auto_email_draft: None,
    email_inbox: int,
    session: str,
    visitor: Callable[[], Visitor],
    admin: Agent,
) -> None:
    person = visitor()
    person.say(QUESTION)
    (answer,) = until(lambda: person.replies() or None, timeout=30)
    assert "Wednesdays from 5pm to 8pm" in answer
    web = last_record(person.conversation_id or 0)
    assert (web["decision"], web["mode"], web["mode_from"]) == (
        "answered",
        "auto",
        "override global",
    )

    mail_id = deliver(email_inbox, subject="Opening hours", body=QUESTION)["conversation"]
    mail = last_record(mail_id)
    assert (mail["decision"], mail["delivery"], mail["mode"], mail["mode_from"]) == (
        "answer_held",
        "held",
        "draft",
        "override channel email",
    )
    quiet_for(lambda: bool(public_replies(admin, mail_id)), 3)
    assert any(
        n.startswith("inbox-core drafted a reply")
        and n.endswith("Delivery mode: draft, the runtime setting for email.")
        for n in until(lambda: notes(admin, mail_id) or None, timeout=30)
    )

    held = drafts(session, mail_id)
    assert (held["mode"], held["mode_from"]) == ("draft", "the runtime setting for email")
    assert [d["held_because"] for d in held["drafts"]] == ["draft mode"]
    website = drafts(session, person.conversation_id or 0)
    assert (website["mode"], website["mode_from"], website["drafts"]) == (
        "auto",
        "the runtime setting for every channel",
        [],
    )

    # The reviewer sends the held answer; it reaches the email conversation.
    (draft,) = held["drafts"]
    sent = tab(
        "POST",
        f"/tab/conversations/{mail_id}/drafts/{draft['id']}/send",
        session=session,
        body={"action_token": draft["action_token"], "text": draft["text"]},
    )
    assert sent.status_code == 200, sent.text
    (reply,) = until(lambda: public_replies(admin, mail_id) or None, timeout=30)
    assert "Wednesdays from 5pm to 8pm" in reply


def test_an_inbox_mode_comes_before_its_channels(
    web_auto_email_draft: None, email_inbox: int, admin: Agent
) -> None:
    stack("mode", "auto", "email=draft", f"inbox:{email_inbox}=auto")
    mail_id = deliver(email_inbox, subject="Opening hours", body=QUESTION)["conversation"]
    mail = last_record(mail_id)
    assert (mail["decision"], mail["mode"], mail["mode_from"]) == (
        "answered",
        "auto",
        f"override inbox {email_inbox}",
    )
    assert until(lambda: public_replies(admin, mail_id) or None, timeout=30)
