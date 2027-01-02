"""Erasing one person with ``demo.sh erase`` against the running demo bundle.

Intent: the privacy review's gap list, which found that erasing a person took
four manual steps (docs/erase-one-person.md). The command itself, and what it
leaves in the core's store, are owned by ``tests/e2e/test_17_erase.py``; this
checks the bundle's own way in: the reset container, which holds the
administrator's token, against the bundle's Chatwoot.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from tests.demo_e2e.bundle import Owner, Visitor, demo, until


def test_demo_sh_erase_removes_one_person_and_no_one_else(
    visitor: Callable[[], Visitor], owner: Owner
) -> None:
    person, someone_else = visitor(), visitor()
    person.say("What are your opening hours?")
    someone_else.say("Where is the library?")
    until(person.replies)
    until(someone_else.replies)
    gone, kept = person.conversation_id or 0, someone_else.conversation_id or 0
    contact = owner.conversation(gone)["meta"]["sender"]["id"]

    report = json.loads(demo("erase", str(contact)))

    (erased,) = report["contacts"]
    assert erased["contact"] == contact
    assert erased["conversations_deleted"] == 1
    assert erased["contact_deleted"] is True
    assert erased["failures"] == 0
    assert owner.call("GET", f"/conversations/{gone}").status_code == 404
    # Chatwoot deletes a contact in a background job too.
    until(lambda: owner.call("GET", f"/contacts/{contact}").status_code == 404, timeout=60)
    assert owner.call("GET", f"/conversations/{kept}").status_code == 200
