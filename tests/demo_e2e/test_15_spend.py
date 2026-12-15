"""The gateway's spend records, from a visitor's message to ``demo.sh spend``.

Every model call inbox-core makes is recorded by the gateway with its tags (the
client, the kind of channel, the Chatwoot inbox and the purpose), and never with
what the visitor wrote. That a provider's echo is kept out too, that the rows
outlive a restart and are deleted after 90 days, and the alerts, are
deploy/tests/spend_records_test.sh's.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from tests.demo_e2e.bundle import Visitor, compose, demo, unique, until


def rows_tagged(*tags: str) -> int:
    """How many of the gateway's rows carry every tag in ``tags``."""
    # The tags are this file's own constants, never input.
    wanted = json.dumps(list(tags))
    query = f"SELECT count(*) FROM \"LiteLLM_SpendLogs\" WHERE request_tags @> '{wanted}'::jsonb"  # noqa: S608
    out = compose(
        "exec", "-T", "postgres", "psql", "-U", "postgres", "-d", "litellm", "-At", "-c", query
    )
    return int(out.strip())


def test_a_visitors_message_is_recorded_with_its_tags_and_never_its_words(
    visitor: Callable[[], Visitor],
) -> None:
    before = rows_tagged("channel:web_widget", "purpose:answer")
    phrase = unique("What are your opening hours, asks")
    person = visitor()
    person.say(phrase)
    until(person.replies)

    # The gateway writes its rows in batches.
    until(lambda: rows_tagged("channel:web_widget", "purpose:answer") > before, timeout=60)
    assert rows_tagged("client:quillmoor-cycle-works", "channel:web_widget", "purpose:triage") > 0

    dump = compose(
        "exec", "-T", "postgres", "pg_dump", "-U", "postgres", "-d", "litellm", timeout=120
    )
    assert "LiteLLM_SpendLogs" in dump
    assert phrase.rsplit(" ", 1)[1] not in dump

    out = demo("spend")
    assert out.startswith("Model spend\n")
    assert "of 1.00 US dollars spent" in out or "Nothing spent in the current window" in out
    for line in ("route stand-in", "channel web_widget", "purpose triage", "purpose answer"):
        assert f"\n{line} " in out, out
    assert "Fallbacks to the next route: 0 today" in out
