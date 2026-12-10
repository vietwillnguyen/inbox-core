"""The audit records outlive the service's container: they are a file on its data volume.

The deploy agent's redeploy recreates the container (``demo.sh up`` runs
``up --force-recreate inbox-core``), which empties its log; the records must
not go with it.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable

from tests.demo_e2e.bundle import Visitor, audit_for, audit_lines, compose, until


def service_answers() -> bool:
    try:
        compose(
            "exec",
            "-T",
            "inbox-core",
            "/app/.venv/bin/python",
            "-c",
            "import urllib.request; "
            "urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)",
        )
    except subprocess.CalledProcessError:
        return False
    return True


def test_the_audit_records_survive_a_recreated_container(
    visitor: Callable[[], Visitor],
) -> None:
    person = visitor()
    person.say("What are your opening hours?")
    (record,) = until(lambda: audit_for(person.conversation_id or 0))
    before = audit_lines()

    compose("up", "-d", "--force-recreate", "--no-deps", "inbox-core")
    until(service_answers, timeout=120, every=2)

    assert audit_lines()[: len(before)] == before
    assert audit_for(person.conversation_id or 0) == [record]
    # The records hold no message text.
    assert "opening hours" not in "\n".join(audit_lines()).lower()
