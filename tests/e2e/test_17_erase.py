"""Erasing one person with one command against the running stack.

Intent: the privacy review's gap list, which found that erasing a person took
four manual steps (docs/erase-one-person.md).
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable

import pytest

from tests.e2e.stack import Agent, Visitor, core_content, stack, until

MODE = "auto"
pytestmark = pytest.mark.usefixtures("mode")


def test_one_command_erases_a_person_and_no_one_else(
    visitor: Callable[[], Visitor], admin: Agent
) -> None:
    person, someone_else = visitor(), visitor()
    person.say("What are your opening hours?")
    someone_else.say("Where is the library?")
    until(person.replies, timeout=30)
    until(someone_else.replies, timeout=30)
    gone, kept = person.conversation_id or 0, someone_else.conversation_id or 0
    contact = admin.conversation(gone)["meta"]["sender"]["id"]
    assert all(core_content(gone))

    report = json.loads(stack("erase", str(contact)))

    (erased,) = report["contacts"]
    assert erased["contact"] == contact
    assert erased["found_in_chatwoot"] is True
    assert erased["conversations_deleted"] == 1
    assert erased["contact_deleted"] is True
    assert erased["messages_erased"] >= 2
    assert erased["failures"] == 0
    assert admin.call("GET", f"/conversations/{gone}").status_code == 404
    # Chatwoot deletes a contact in a background job too.
    until(lambda: admin.call("GET", f"/contacts/{contact}").status_code == 404, timeout=60)
    # The core keeps the skeleton (dedupe and metrics read it) but not the text.
    left = core_content(gone)
    assert left
    assert not any(left)
    assert admin.call("GET", f"/conversations/{kept}").status_code == 200
    assert all(core_content(kept))

    # Run again, as after a restore: nothing is left, and it says so.
    with pytest.raises(subprocess.CalledProcessError) as again:
        stack("erase", str(contact))
    assert again.value.returncode == 3
    assert "nothing found in Chatwoot or in the store" in again.value.stderr
