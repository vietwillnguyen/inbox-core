"""Erasing one person with one command, in Chatwoot and in the core's store.

Intent: the privacy review's gap list, which found that erasing a person took
four manual steps (docs/erase-one-person.md), one of them Python pasted into
the service's container.
"""

from __future__ import annotations

from typing import Any

from inbox_core.chatwoot.api import ChatwootApi
from inbox_core.chatwoot.erase import ErasureReport, erase_contact
from tests.chatwoot.conftest import Stack, message_payload
from tests.chatwoot.fake import ACCOUNT, ADMIN_TOKEN, BOT_TOKEN, FakeChatwoot

PERSON, SOMEONE_ELSE = 50, 51


def admin_of(fake: FakeChatwoot, token: str = ADMIN_TOKEN) -> ChatwootApi:
    return ChatwootApi("http://chatwoot.test", ACCOUNT, token, transport=fake.transport())


def someone_else_says(stack: Stack, conversation_id: int, message_id: int, text: str) -> None:
    stack.chatwoot.conversation(conversation_id, contact=SOMEONE_ELSE)
    stack.chatwoot.message(message_id, conversation_id, text)
    payload = message_payload(conversation_id, message_id, text)
    payload["sender"]["id"] = SOMEONE_ELSE
    assert stack.webhook(payload).status_code == 200


def kept_content(stack: Stack, conversation_id: int) -> list[bool]:
    """Whether each stored message of a Chatwoot conversation still has its text."""
    store: Any = stack.parts.store
    conversation = store.find_conversation("chatwoot", str(conversation_id))
    assert conversation is not None
    return [store.read_content(m.id) is not None for m in store.messages_in(conversation.id)]


def test_a_person_goes_from_chatwoot_and_the_store_and_no_one_else_does(stack: Stack) -> None:
    # The person wrote twice, in two conversations; someone else wrote once.
    assert stack.visitor_says(1, 11, "What are your opening hours?").status_code == 200
    assert stack.visitor_says(2, 12, "Where is the library?").status_code == 200
    someone_else_says(stack, 3, 13, "What are your opening hours?")
    held = kept_content(stack, 1) + kept_content(stack, 2)
    assert held
    assert all(held)

    report = erase_contact(admin_of(stack.chatwoot), stack.parts.store, contact_id=PERSON)

    assert report == ErasureReport(
        contact=PERSON,
        found_in_chatwoot=True,
        conversations_deleted=2,
        contact_deleted=True,
        messages_erased=len(held),
        failures=0,
    )
    assert sorted(stack.chatwoot.conversations) == [3]
    assert stack.chatwoot.contacts == {SOMEONE_ELSE}
    assert not any(kept_content(stack, 1) + kept_content(stack, 2))
    assert all(kept_content(stack, 3))


def test_a_second_run_finds_nothing_left(stack: Stack) -> None:
    assert stack.visitor_says(1, 11, "What are your opening hours?").status_code == 200
    erase_contact(admin_of(stack.chatwoot), stack.parts.store, contact_id=PERSON)
    again = erase_contact(admin_of(stack.chatwoot), stack.parts.store, contact_id=PERSON)
    assert again == ErasureReport(PERSON, False, 0, False, 0, 0)


def test_more_conversations_than_chatwoot_lists_at_once_all_go(stack: Stack) -> None:
    # Chatwoot lists a contact's 25 most recent conversations; the person had 30.
    for conversation_id in range(1, 31):
        stack.chatwoot.conversation(conversation_id, contact=PERSON)
        stack.chatwoot.conversations[conversation_id]["last_activity_at"] += conversation_id
    report = erase_contact(admin_of(stack.chatwoot), stack.parts.store, contact_id=PERSON)
    assert (report.conversations_deleted, report.contact_deleted, report.failures) == (30, True, 0)
    assert stack.chatwoot.conversations == {}


def test_it_waits_for_chatwoots_background_delete_before_deleting_the_contact(
    stack: Stack,
) -> None:
    stack.chatwoot.delete_lag = 3
    stack.chatwoot.conversation(1, contact=PERSON)
    slept: list[float] = []
    report = erase_contact(
        admin_of(stack.chatwoot), stack.parts.store, contact_id=PERSON, sleep=slept.append
    )
    assert (report.conversations_deleted, report.contact_deleted) == (1, True)
    assert slept
    assert stack.chatwoot.contacts == set()


def test_a_delete_that_never_lands_keeps_the_contact_and_still_erases_the_store(
    stack: Stack,
) -> None:
    assert stack.visitor_says(1, 11, "What are your opening hours?").status_code == 200
    stack.chatwoot.delete_lag = 10_000
    report = erase_contact(
        admin_of(stack.chatwoot),
        stack.parts.store,
        contact_id=PERSON,
        sleep=lambda _: None,
        wait_seconds=1.0,
    )
    assert (report.contact_deleted, report.failures) == (False, 1)
    assert PERSON in stack.chatwoot.contacts
    assert report.messages_erased > 0
    assert not any(kept_content(stack, 1))


def test_the_bots_token_cannot_delete_anything_in_chatwoot(stack: Stack) -> None:
    stack.chatwoot.conversation(1, contact=PERSON)
    report = erase_contact(
        admin_of(stack.chatwoot, BOT_TOKEN), stack.parts.store, contact_id=PERSON
    )
    assert (report.conversations_deleted, report.contact_deleted, report.failures) == (0, False, 1)
    assert 1 in stack.chatwoot.conversations
    assert PERSON in stack.chatwoot.contacts


def test_an_unknown_contact_is_found_nowhere(stack: Stack) -> None:
    report = erase_contact(admin_of(stack.chatwoot), stack.parts.store, contact_id=99)
    assert report == ErasureReport(99, False, 0, False, 0, 0)
