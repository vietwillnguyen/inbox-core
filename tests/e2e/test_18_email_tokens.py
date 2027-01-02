"""A Gmail inbox's sign-in tokens, as Chatwoot keeps them in the real local stack.

Intent: the privacy review's gap list, which found Chatwoot keeping the access
and refresh tokens of a Gmail or Outlook inbox in its database in plain text.
``deploy/chatwoot/email_tokens.rb`` encrypts them with Chatwoot's own keys.

Each test makes a ``Channel::Email`` as Chatwoot's Google sign-in leaves it
(provider ``google``, the tokens in ``provider_config``), with made-up tokens
and no sign-in: nothing reaches Google. The column is read twice: as stored,
with SQL past the model, and as Chatwoot reads it, in the rails container and
in the sidekiq one, whose jobs fetch the mail and refresh the tokens. Without
Chatwoot's encryption keys the seed stops, so no stack keeps the tokens in
plain text unawares.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator

import pytest

from tests.e2e.stack import compose, rails, seed_stops, stack


def stored(channel: int) -> str:
    """The column as Postgres holds it.

    Read as text under another name: under its own, Rails would decrypt it as the model's column.
    """
    out = rails(
        f"puts Channel::Email.where(id: {int(channel)})"
        ".pick(Arel.sql('provider_config::text AS stored_text'))"
    )
    return out.strip().splitlines()[-1]


def read_back(container: str, channel: int) -> dict[str, str]:
    """The column as Chatwoot reads it, in ``container``; its last line is the JSON."""
    out = compose(
        "exec",
        "-T",
        container,
        "bundle",
        "exec",
        "rails",
        "runner",
        f"puts Channel::Email.find({int(channel)}).provider_config.to_json",
        timeout=180,
    )
    return dict(json.loads(out.strip().splitlines()[-1]))


def made_up_tokens() -> dict[str, str]:
    code = uuid.uuid4().hex
    return {
        "access_token": f"made-up-access-{code}",
        "refresh_token": f"made-up-refresh-{code}",
        "expires_on": "2027-01-01 10:00:00 UTC",
    }


@pytest.fixture
def channel(account: int) -> Iterator[int]:
    """A Gmail inbox's channel with made-up tokens, as Chatwoot's sign-in makes it."""
    mailbox = f"tokens-{uuid.uuid4().hex[:8]}@brambleford-tools.example"
    out = rails(
        f"c = Channel::Email.create!(account_id: {account}, email: '{mailbox}', "
        f"provider: 'google', provider_config: {json.dumps(made_up_tokens())}); puts c.id"
    )
    channel_id = int(out.strip().splitlines()[-1])
    yield channel_id
    rails(f"Channel::Email.find_by(id: {channel_id})&.destroy!")


def test_a_gmail_inboxs_tokens_are_stored_encrypted_and_read_back_by_chatwoot(
    channel: int,
) -> None:
    tokens = read_back("rails", channel)
    raw = stored(channel)
    assert tokens["refresh_token"] not in raw
    assert tokens["access_token"] not in raw
    # Active Record encryption's message: the ciphertext and its headers.
    assert set(json.loads(raw)) == {"p", "h"}
    assert tokens["refresh_token"].startswith("made-up-refresh-")
    assert read_back("sidekiq", channel) == tokens


def test_tokens_stored_before_in_plain_text_are_encrypted_by_the_seed(channel: int) -> None:
    plain = made_up_tokens()
    # As Chatwoot wrote them before email_tokens.rb.
    rails(
        f"Channel::Email.where(id: {int(channel)})"
        f".update_all(['provider_config = ?::jsonb', {json.dumps(json.dumps(plain))}])"
    )
    assert json.loads(stored(channel)) == plain
    assert read_back("rails", channel) == plain

    stack("seed")

    raw = stored(channel)
    assert plain["refresh_token"] not in raw
    assert set(json.loads(raw)) == {"p", "h"}
    assert read_back("rails", channel) == plain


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
