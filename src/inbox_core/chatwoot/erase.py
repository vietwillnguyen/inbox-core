"""Erasing one person on request, in Chatwoot and in the core's store, in one run.

A person is one Chatwoot contact for each channel they wrote on.
:func:`erase_contact` deletes every conversation of a contact, waits for
Chatwoot's background deletion to land, deletes the contact, and then erases
the content of every message the core's store holds from that contact
(:meth:`~inbox_core.store.ConversationStore.erase_sender`), with the sender key
the service derives from the account and contact ids, so no name is needed.

Chatwoot lists at most 25 of a contact's conversations at once, so the
deleting repeats until none is left. The contact is deleted only once its
conversations are gone; until then it is a failure, and a second run
finishes it. The core's store is erased in any case, even when Chatwoot
fails or no longer has the contact, so a run after a restore, or a second
run, also finishes what the first began.

Deleting is for administrators only, so the run uses an administrator's
token, never the bot's, like retention (:mod:`inbox_core.chatwoot.retention`).
The report holds ids and counts only. The decision records in the audit file
stay: they hold a conversation number and a one-way code, never a message or
a name, and retention trims them (:func:`inbox_core.retention.trim_audit`).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass

from inbox_core.chatwoot.api import ChatwootApi, ChatwootError
from inbox_core.chatwoot.retention import wait_until_deleted
from inbox_core.messages import make_sender_key
from inbox_core.store import ConversationStore

__all__ = ["MAX_ROUNDS", "ErasureReport", "erase_contact"]

logger = logging.getLogger("inbox_core.chatwoot.erase")

MAX_ROUNDS = 200
"""Listings of at most 25 conversations one contact's erasure goes through: 5,000 conversations."""


@dataclass(frozen=True)
class ErasureReport:
    """What erasing one contact did.

    ``found_in_chatwoot`` is False when Chatwoot had no such contact (already
    deleted, or a wrong id). ``messages_erased`` counts the core's messages
    whose content went in this run.
    """

    contact: int
    found_in_chatwoot: bool
    conversations_deleted: int
    contact_deleted: bool
    messages_erased: int
    failures: int

    def to_dict(self) -> dict[str, object]:
        """A JSON-ready dictionary."""
        return asdict(self)


def _delete_conversations(
    admin: ChatwootApi,
    contact_id: int,
    *,
    sleep: Callable[[float], object],
    wait_seconds: float,
) -> tuple[bool, int, int]:
    """Delete every conversation of the contact: (found, deleted, failures)."""
    deleted = 0
    for round_number in range(MAX_ROUNDS):
        try:
            listed = admin.contact_conversation_ids(contact_id)
        except ChatwootError as exc:
            if exc.status == 404 and round_number == 0:
                return False, 0, 0
            logger.warning("could not list contact %s's conversations: %s", contact_id, exc.status)
            return True, deleted, 1
        if not listed:
            return True, deleted, 0
        accepted: list[int] = []
        refused = 0
        for conversation_id in listed:
            try:
                admin.delete_conversation(conversation_id)
                accepted.append(conversation_id)
            except ChatwootError as exc:
                refused += 1
                logger.warning("could not delete conversation %s: %s", conversation_id, exc.status)
        left = wait_until_deleted(admin, accepted, sleep=sleep, wait_seconds=wait_seconds)
        deleted += len(accepted) - len(left)
        if refused or left:
            # The next listing would show the same conversations again.
            return True, deleted, refused + len(left)
    logger.warning("contact %s still has conversations after %s rounds", contact_id, MAX_ROUNDS)
    return True, deleted, 1


def erase_contact(
    admin: ChatwootApi,
    store: ConversationStore,
    *,
    contact_id: int,
    sleep: Callable[[float], object] = time.sleep,
    wait_seconds: float = 60.0,
) -> ErasureReport:
    """Delete a contact and its conversations in Chatwoot, and erase its content in the store."""
    if isinstance(contact_id, bool) or not isinstance(contact_id, int) or contact_id < 1:
        raise ValueError("a contact id is a whole number of at least 1")
    found, deleted, failures = _delete_conversations(
        admin, contact_id, sleep=sleep, wait_seconds=wait_seconds
    )
    contact_deleted = False
    if found and not failures:
        try:
            admin.delete_contact(contact_id)
            contact_deleted = True
        except ChatwootError as exc:
            failures += 1
            logger.warning("could not delete contact %s: %s", contact_id, exc.status)
    key = make_sender_key(f"chatwoot-contact:{admin.account_id}:{contact_id}")
    erased = store.erase_sender(key)
    report = ErasureReport(contact_id, found, deleted, contact_deleted, erased, failures)
    logger.info("erased contact: %s", report.to_dict())
    return report
