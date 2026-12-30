"""Repair advice goes to a person, who presses Draft a reply and sends or discards the draft.

The shop's assistant does not answer repair advice on its own (docs/demo.md, "How it
behaves"): the visitor gets the holding message, and the owner presses Draft a reply on
the conversation in the draft tab to have the assistant write one from the knowledge
base. Nothing of the draft reaches the visitor until the owner sends it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx

from inbox_core.on_demand import REQUESTED_DRAFT
from tests.demo_e2e.bundle import Owner, Visitor, audit_for, quiet_for, until
from tests.demo_e2e.test_1_visitor import HOLDING

QUESTION = "My gears keep skipping when I pedal hard. Anything I can try at home?"


def tab(bundle: dict[str, str], method: str, path: str, session: str, body: Any = None) -> Any:
    response = httpx.request(
        method,
        f"{bundle['BOT_ORIGIN']}{path}",
        headers={"Origin": bundle["BOT_ORIGIN"], "Authorization": f"Bearer {session}"},
        json=body,
        timeout=20,
    )
    assert response.status_code == 200, response.text
    return response.json()


def handed_off(person: Visitor, owner: Owner) -> None:
    """The visitor's question is handed to a person: they are told so, and it is open."""
    (reply,) = until(person.replies)
    assert HOLDING in reply
    (record,) = until(lambda: audit_for(person.conversation_id or 0))
    assert (record["category"], record["tier"], record["decision"]) == (
        "repair_advice",
        "needs_admin",
        "handed_off",
    )
    until(lambda: owner.conversation(person.conversation_id or 0)["status"] == "open")


def drafts(bundle: dict[str, str], person: Visitor, session: str) -> list[dict[str, Any]]:
    """The drafts waiting in the visitor's conversation, as the tab lists them."""
    path = f"/tab/conversations/{person.conversation_id}/drafts"
    found: list[dict[str, Any]] = tab(bundle, "GET", path, session)["drafts"]
    return found


def press_draft_a_reply(bundle: dict[str, str], person: Visitor, session: str) -> dict[str, Any]:
    """Press Draft a reply in the tab, as the owner, and read back the draft it wrote."""
    path = f"/tab/conversations/{person.conversation_id}/draft-reply"
    pressed = tab(bundle, "POST", path, session)
    assert pressed["outcome"] == "drafted", pressed
    (draft,) = drafts(bundle, person, session)
    assert (draft["id"], draft["held_because"]) == (pressed["draft_id"], REQUESTED_DRAFT)
    return draft


def test_repair_advice_goes_to_a_person_who_drafts_edits_and_sends_a_reply(
    visitor: Callable[[], Visitor], owner: Owner, bundle: dict[str, str], tab_session: str
) -> None:
    person = visitor()
    person.say(QUESTION)
    handed_off(person, owner)

    draft = press_draft_a_reply(bundle, person, tab_session)
    assert draft["category"] == "repair_advice"
    assert "barrel adjuster" in draft["text"]
    assert draft["sources"][0]["id"] == "QCW-25"
    # The owner reviews exactly what the visitor will get, public link included.
    assert "\n\nMore: https://quillmoor-cycles.example/guides/gears" in draft["text"]
    assert "Source" not in draft["text"]
    assert "QCW-" not in draft["text"]
    admin_id = bundle["CHATWOOT_ADMIN_USER_ID"]
    assert any(
        f"written on request of agent {admin_id}" in note
        for note in owner.notes(person.conversation_id or 0)
    )
    quiet_for(lambda: len(person.replies()) > 1, 4)

    edited = draft["text"] + "\n\nChecked by a mechanic."
    path = f"/tab/conversations/{person.conversation_id}/drafts/{draft['id']}/send"
    sent = tab(
        bundle, "POST", path, tab_session, {"action_token": draft["action_token"], "text": edited}
    )
    assert sent["outcome"] == "sent_edited"
    until(lambda: len(person.replies()) == 2)
    assert person.replies()[1] == edited
    assert not any("QCW-" in text for text in person.everything())
    assert not any("Gears skipping" in text for text in person.everything())
    assert any(
        f"sent edited by agent {admin_id}" in note
        for note in owner.notes(person.conversation_id or 0)
    )


def test_a_discarded_draft_never_reaches_the_visitor(
    visitor: Callable[[], Visitor], owner: Owner, bundle: dict[str, str], tab_session: str
) -> None:
    person = visitor()
    person.say("How often should I oil my chain?")
    handed_off(person, owner)
    draft = press_draft_a_reply(bundle, person, tab_session)
    path = f"/tab/conversations/{person.conversation_id}/drafts/{draft['id']}/discard"
    assert (
        tab(bundle, "POST", path, tab_session, {"action_token": draft["action_token"]})["outcome"]
        == "discarded"
    )
    assert drafts(bundle, person, tab_session) == []
    quiet_for(lambda: len(person.replies()) > 1, 4)
