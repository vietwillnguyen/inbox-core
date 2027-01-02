"""A Gmail inbox's sign-in tokens, as Chatwoot keeps them in the real local stack.

Intent and checks: ``tests/email_tokens.py``, shared with the demo bundle's suite.
Without Chatwoot's encryption keys the seed stops, so no stack keeps the tokens
in plain text unawares.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests import email_tokens
from tests.e2e.stack import compose, seed_stops, stack


def run(container: str, ruby: str) -> str:
    return compose("exec", "-T", container, "bundle", "exec", "rails", "runner", ruby, timeout=180)


@pytest.fixture
def channel(account: int) -> Iterator[int]:
    made = email_tokens.make_gmail_channel(run, account)
    yield made
    email_tokens.remove_channel(run, made)


def test_a_gmail_inboxs_tokens_are_stored_encrypted_and_read_back_by_chatwoot(
    channel: int,
) -> None:
    email_tokens.check_a_new_channel(run, channel)


def test_tokens_stored_before_in_plain_text_are_encrypted_by_the_seed(channel: int) -> None:
    email_tokens.check_the_seed_encrypts_plain_text(run, channel, lambda: stack("seed"))


def test_the_seed_stops_without_chatwoots_encryption_keys_when_no_instagram_login_is_set() -> None:
    # With no Instagram login set, only the email inboxes' tokens need the keys.
    reason = seed_stops(
        {
            "ACTIVE_RECORD_ENCRYPTION_PRIMARY_KEY": "",
            "INSTAGRAM_CONFIGURATION_ID": "",
            "INSTAGRAM_APP_ID": "",
        }
    )
    assert "email inboxes' sign-in tokens would be kept in plain text" in reason
