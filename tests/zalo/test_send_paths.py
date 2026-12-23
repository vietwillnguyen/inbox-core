"""The relay's ways to reach a customer or write to Chatwoot each have one caller.

Intent source: the task's brief (a reply goes out only from a person's or the
assistant's reply in Chatwoot; message text reaches nothing else) and the
project's rule that every send path is pinned, as in ``test_send_paths`` for
the Chatwoot connection.
"""

from __future__ import annotations

from tests.chatwoot.test_send_paths import calls_of


def test_zalo_is_written_to_only_by_the_relays_send_step() -> None:
    assert calls_of("send_text") == [("zalo/relay.py", "Relay._send_part")] * 2
    assert calls_of("_send_part") == [("zalo/relay.py", "Relay.send_reply")]


def test_a_reply_is_sent_only_for_chatwoots_inbox_webhook() -> None:
    assert calls_of("send_reply") == [("zalo/app.py", "create_app.chatwoot_webhook.send")]


def test_chatwoot_is_written_to_only_by_the_relays_inbound_step_and_its_notes() -> None:
    assert sorted(calls_of("post_message")) == [
        ("zalo/relay.py", "Relay._note"),
        ("zalo/relay.py", "Relay._post_in"),
        ("zalo/relay.py", "Relay._post_in"),
        ("zalo/relay.py", "Relay._post_in"),
    ]
