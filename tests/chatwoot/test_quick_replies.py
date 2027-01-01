"""Quick replies on Chatwoot: the tap event, the posted menu, the stored offer, the figures.

Intent (INC-133, approved plan): a website tap arrives as Chatwoot's signed ``message_updated``
for an ``input_select`` message this service posted, with the submitted value; Chatwoot sends
the same event on a read, accepts any value and accepts a replacement, so only the first value
the stored menu offered counts, once. Overview adds "by a quick reply" and "most tapped";
the publish check names a button whose entry is missing or expired.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from inbox_core.chatwoot.api import ConversationFacts, MessageFacts
from inbox_core.chatwoot.console import jsonl_audit_reader, overview_view
from inbox_core.chatwoot.service import channel_kind
from inbox_core.chatwoot.sink import ChatwootReplySink
from inbox_core.chatwoot.webhook import classify_event
from inbox_core.examples.demo import EXAMPLE_DIR
from inbox_core.messages import OutboundReply
from inbox_core.pipeline import JsonlAuditSink
from inbox_core.quick_replies import MenuOffer, item_value
from tests.chatwoot.conftest import Stack, build_stack, message_payload

MENU = "v1:hours"


def tap_payload(
    conversation_id: int,
    message_id: int,
    values: list[str],
    *,
    content_type: str = "input_select",
) -> dict[str, Any]:
    """``message_updated`` as Chatwoot sends it after a visitor submits an input_select."""
    payload = message_payload(
        conversation_id, message_id, "Choose one:", message_type="outgoing", event="message_updated"
    )
    payload["content_type"] = content_type
    payload["content_attributes"] = {
        "items": [{"title": "Hours", "value": MENU}],
        "submitted_values": [{"title": "Hours", "value": value} for value in values],
    }
    return payload


class TestTheTapEvent:
    def test_a_submitted_value_is_a_tap(self) -> None:
        event = classify_event(tap_payload(10, 7, [MENU]))
        assert (event.kind, event.values, event.message_id) == ("quick_reply_tap", (MENU,), 7)

    def test_a_read_with_no_value_is_ignored(self) -> None:
        event = classify_event(tap_payload(10, 7, []))
        assert event.kind == "ignored"

    def test_an_update_of_another_kind_of_message_is_ignored(self) -> None:
        event = classify_event(tap_payload(10, 7, [MENU], content_type="text"))
        assert event.kind == "ignored"

    def test_a_private_note_is_never_a_tap(self) -> None:
        payload = tap_payload(10, 7, [MENU])
        payload["private"] = True
        assert classify_event(payload).kind == "ignored"


# ---- the service, over a fake Chatwoot -------------------------------------------------


KNOWLEDGE = """# Brambleford Tool Library

## TL-01 Opening hours
Reply: We are open Wednesdays 5pm to 8pm and Saturdays 10am to 2pm.
The library is open on Wednesdays from 5pm to 8pm and on Saturdays from 10am to 2pm.

## TL-02 Location
The library is in the old bus depot at 4 Mill Yard.
"""

QUICK = """
[quick_replies.welcome]
en = "Welcome to the library."

[[quick_replies.buttons]]
id = "hours"
entry = "TL-01"
in_welcome = true
[quick_replies.buttons.words]
en = "Opening hours"
es = "Horario"

[[quick_replies.buttons]]
id = "where"
entry = "TL-02"
in_welcome = true
[quick_replies.buttons.words]
en = "Where are you"
"""


def quick_stack(tmp_path: Path, mode: str = "auto") -> Stack:
    source = (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
    config = tmp_path / "client.toml"
    config.write_text(source + QUICK, encoding="utf-8")
    knowledge = tmp_path / "knowledge.md"
    knowledge.write_text(KNOWLEDGE, encoding="utf-8")
    built = build_stack(
        tmp_path,
        mode=mode,
        env={"INBOX_CORE_CONFIG": str(config), "INBOX_CORE_KNOWLEDGE": str(knowledge)},
    )
    # Chatwoot keeps what the service posts, so a menu is a message a tap can name.
    built.chatwoot.records_sends = True
    return built


def menu_posts(stack: Stack, conversation_id: int) -> list[dict[str, Any]]:
    return [
        body
        for kind, cid, body in stack.chatwoot.writes
        if kind == "message"
        and cid == conversation_id
        and body.get("content_type") == "input_select"
    ]


def test_a_greeting_posts_the_welcome_menu(tmp_path: Path) -> None:
    stack = quick_stack(tmp_path)
    stack.visitor_says(10, 1, "hello")
    (menu,) = menu_posts(stack, 10)
    assert menu["content"] == "Welcome to the library."
    items = menu["content_attributes"]["items"]
    assert [i["title"] for i in items] == ["Opening hours", "Where are you", "Talk to a person"]
    quick = stack.parts.pipeline.quick_replies
    assert quick is not None
    assert items[0]["value"] == item_value(quick.version(), "hours")


def test_a_tap_is_answered_once_whatever_is_resubmitted(tmp_path: Path) -> None:
    stack = quick_stack(tmp_path)
    stack.visitor_says(10, 1, "hello")
    posted_id = stack.chatwoot.next_id
    items = menu_posts(stack, 10)[0]["content_attributes"]["items"]
    hours, where = items[0]["value"], items[1]["value"]

    # Chatwoot sends message_updated on a read too: no value, no answer.
    sent = len(stack.chatwoot.public_messages(10))
    stack.webhook(tap_payload(10, posted_id, []))
    assert len(stack.chatwoot.public_messages(10)) == sent

    response = stack.webhook(tap_payload(10, posted_id, [hours]))
    assert response.status_code == 200
    answers = stack.chatwoot.public_messages(10)
    assert len(answers) == sent + 1
    assert answers[-1].startswith("We are open Wednesdays 5pm to 8pm")

    # The same value again (a webhook retry) and a replacement value (Chatwoot accepts one)
    # are the same tap on the same menu: neither is answered.
    sent = len(answers)
    stack.webhook(tap_payload(10, posted_id, [hours]))
    assert len(stack.chatwoot.public_messages(10)) == sent
    stack.webhook(tap_payload(10, posted_id, [where]))
    assert len(stack.chatwoot.public_messages(10)) == sent
    taps = [r for r in stack.audit.records if "quick_reply:hours" in r.tags]
    assert [(r.handler, r.delivery) for r in taps] == [("quick_reply", "sent")]
    assert not [r for r in stack.audit.records if "quick_reply:where" in r.tags]


def test_a_value_the_menu_did_not_offer_is_refused(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    stack = quick_stack(tmp_path)
    stack.visitor_says(10, 1, "hello")
    posted_id = stack.chatwoot.next_id
    sent = len(stack.chatwoot.public_messages(10))
    with caplog.at_level("WARNING"):
        stack.webhook(tap_payload(10, posted_id, ["v1:ghost"]))
    assert len(stack.chatwoot.public_messages(10)) == sent
    assert "a value the menu did not offer" in caplog.text


def test_a_tap_on_a_message_this_service_never_posted_is_refused(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    stack = quick_stack(tmp_path)
    stack.visitor_says(10, 1, "hello")
    sent = len(stack.chatwoot.public_messages(10))
    with caplog.at_level("WARNING"):
        stack.webhook(tap_payload(10, 1, [MENU]))  # the visitor's own message
    assert len(stack.chatwoot.public_messages(10)) == sent
    assert "not a menu this service posted" in caplog.text


@dataclass
class SinkApi:
    """Just the calls the sink makes; keeps each post's text and buttons."""

    posted: list[tuple[str, tuple[tuple[str, str], ...]]] = field(default_factory=list)

    def send_message(
        self, conversation_id: int, text: str, *, buttons: Sequence[tuple[str, str]] = ()
    ) -> str | None:
        self.posted.append((text, tuple(buttons)))
        return str(len(self.posted))

    def get_conversation(self, conversation_id: int) -> ConversationFacts:
        latest = MessageFacts(
            id=len(self.posted),
            message_type="outgoing",
            private=False,
            sender_type="AgentBot",
            content=self.posted[-1][0] if self.posted else "",
            status="sent",
            source_id=f"mid-{len(self.posted)}",
        )
        return ConversationFacts(
            id=conversation_id,
            account_id=1,
            inbox_id=1,
            status="open",
            labels=(),
            contact_id=50,
            latest=latest,
            channel="Channel::Whatsapp",
        )

    def add_private_note(self, conversation_id: int, text: str) -> str | None:
        return None


def menu_reply(text: str) -> OutboundReply:
    return OutboundReply(
        thread_key="7",
        in_reply_to="1",
        to_address="x",
        text=text,
        language="en",
        kind="quick_reply",
        extension=MenuOffer((("v1:hours", "Opening hours"),), prompt="Choose one:"),
    )


class TestTheMenuOnTheWire:
    """WhatsApp's button message body is at most 1,024 characters."""

    def test_buttons_travel_with_a_short_answer(self) -> None:
        api = SinkApi()
        ChatwootReplySink(api).send_to_public(menu_reply("We open at nine."))  # type: ignore[arg-type]
        assert api.posted == [("We open at nine.", (("v1:hours", "Opening hours"),))]

    def test_a_long_answer_goes_first_and_a_short_prompt_carries_the_buttons(self) -> None:
        api = SinkApi()
        long = "We open at nine. " * 80
        ChatwootReplySink(api).send_to_public(menu_reply(long.strip()))  # type: ignore[arg-type]
        assert [buttons for _, buttons in api.posted] == [(), (("v1:hours", "Opening hours"),)]
        assert api.posted[0][0] == long.strip()
        assert api.posted[1][0] == "Choose one:"


# ---- Overview ---------------------------------------------------------------------------
# A live service appends its audit record to a JSON-lines file, and the Overview reads it back
# through ``jsonl_audit_reader``, which keeps only the fields it names. These tests read the
# service's own records back the same way: records that skipped the reader would keep every
# field, so a field the reader dropped would leave the live figures at zero while they passed.


def tap(stack: Stack, conversation_id: int, message_id: int, title: str) -> None:
    """A visitor of their own greets the service, then taps the welcome button named ``title``."""
    stack.chatwoot.conversation(conversation_id, contact=conversation_id)
    stack.visitor_says(conversation_id, message_id, "hello")
    posted_id = stack.chatwoot.next_id
    items = menu_posts(stack, conversation_id)[0]["content_attributes"]["items"]
    (value,) = [item["value"] for item in items if item["title"] == title]
    stack.webhook(tap_payload(conversation_id, posted_id, [value]))


def overview_from_the_audit_file(stack: Stack, tmp_path: Path) -> dict[str, Any]:
    """The Overview as a live service draws it, from the records it wrote as JSON lines."""
    path = tmp_path / "audit.jsonl"
    sink = JsonlAuditSink(path)
    for record in stack.audit.records:
        sink.emit(record)
    return overview_view(
        jsonl_audit_reader(path),
        inboxes=(),
        mode_for=stack.parts.pipeline.drafts.mode_for,
        kind_of=channel_kind,
        outcomes=stack.parts.store.review_outcomes_between,
        now=datetime.fromtimestamp(stack.clock(), UTC),
    )


def test_the_week_counts_answers_given_by_a_quick_reply_apart_from_the_rest(
    tmp_path: Path,
) -> None:
    stack = quick_stack(tmp_path)
    tap(stack, 10, 1, "Opening hours")
    tap(stack, 11, 2, "Talk to a person")
    stack.chatwoot.conversation(12, contact=12)
    stack.visitor_says(12, 3, "What are your opening hours?")
    week = overview_from_the_audit_file(stack, tmp_path)["week"]
    # Five messages: two greetings, two taps and a typed question. Both welcome menus and the
    # Opening hours answer are quick replies; the typed question's answer is not, and the
    # tap on Talk to a person was handed off, not answered.
    assert (week["messages"], week["answered"], week["by_quick_reply"]) == (5, 4, 3)


def test_most_tapped_counts_buttons_by_tag_and_skips_the_welcome(tmp_path: Path) -> None:
    stack = quick_stack(tmp_path)
    tap(stack, 10, 1, "Where are you")
    stack.clock.offset += timedelta(days=8).total_seconds()  # that tap is now older than the week
    tap(stack, 11, 2, "Opening hours")
    tap(stack, 12, 3, "Opening hours")
    tap(stack, 13, 4, "Where are you")
    assert overview_from_the_audit_file(stack, tmp_path)["most_tapped"] == [
        {"button": "hours", "taps": 2},
        {"button": "where", "taps": 1},
    ]
