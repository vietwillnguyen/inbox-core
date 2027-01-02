"""A Gmail inbox's sign-in tokens, as a running Chatwoot keeps them.

Intent: the privacy review's gap list, which found Chatwoot keeping the access
and refresh tokens of a Gmail or Outlook inbox in its database in plain text.
``deploy/chatwoot/email_tokens.rb`` encrypts them with Chatwoot's own keys.

The checks here are shared by the local stack's and the demo bundle's
end-to-end suites (``tests/e2e/test_18_email_tokens.py``,
``tests/demo_e2e/test_20_email_tokens.py``), which each pass ``run``: a Ruby line
run with ``rails runner`` in one of their Chatwoot containers (``rails`` or
``sidekiq``), returning what it printed.

A channel is made as Chatwoot's Google sign-in leaves it (provider ``google``,
the tokens in ``provider_config``), with made-up tokens and no sign-in: nothing
reaches Google. The column is read twice: as stored, with SQL past the model,
and as Chatwoot reads it, in the rails container and in the sidekiq one, whose
jobs fetch the mail and refresh the tokens.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable

Run = Callable[[str, str], str]


def _last_line(out: str) -> str:
    return out.strip().splitlines()[-1]


def made_up_tokens() -> dict[str, str]:
    code = uuid.uuid4().hex
    return {
        "access_token": f"made-up-access-{code}",
        "refresh_token": f"made-up-refresh-{code}",
        "expires_on": "2027-01-01 10:00:00 UTC",
    }


def make_gmail_channel(run: Run, account: int) -> int:
    mailbox = f"tokens-{uuid.uuid4().hex[:8]}@brambleford-tools.example"
    out = run(
        "rails",
        f"c = Channel::Email.create!(account_id: {int(account)}, email: '{mailbox}', "
        f"provider: 'google', provider_config: {json.dumps(made_up_tokens())}); puts c.id",
    )
    return int(_last_line(out))


def remove_channel(run: Run, channel: int) -> None:
    run("rails", f"Channel::Email.find_by(id: {int(channel)})&.destroy!")


def stored(run: Run, channel: int) -> str:
    """The column as Postgres holds it.

    Read as text under another name: under its own, Rails would decrypt it as the model's column.
    """
    return _last_line(
        run(
            "rails",
            f"puts Channel::Email.where(id: {int(channel)})"
            ".pick(Arel.sql('provider_config::text AS stored_text'))",
        )
    )


def read_back(run: Run, container: str, channel: int) -> dict[str, str]:
    """The column as Chatwoot reads it, in ``container``."""
    out = run(container, f"puts Channel::Email.find({int(channel)}).provider_config.to_json")
    return dict(json.loads(_last_line(out)))


def store_in_plain_text(run: Run, channel: int, tokens: dict[str, str]) -> None:
    """Write ``tokens`` past the model, as Chatwoot wrote them before email_tokens.rb."""
    run(
        "rails",
        f"Channel::Email.where(id: {int(channel)})"
        f".update_all(['provider_config = ?::jsonb', {json.dumps(json.dumps(tokens))}])",
    )


def assert_stored_encrypted(run: Run, channel: int, tokens: dict[str, str]) -> None:
    raw = stored(run, channel)
    assert tokens["refresh_token"] not in raw
    assert tokens["access_token"] not in raw
    # Active Record encryption's message: the ciphertext and its headers.
    assert set(json.loads(raw)) == {"p", "h"}


def check_a_new_channel(run: Run, channel: int) -> None:
    """A channel Chatwoot wrote is stored encrypted, and both containers read it back."""
    tokens = read_back(run, "rails", channel)
    assert tokens["refresh_token"].startswith("made-up-refresh-")
    assert_stored_encrypted(run, channel, tokens)
    assert read_back(run, "sidekiq", channel) == tokens


def check_the_seed_encrypts_plain_text(run: Run, channel: int, seed: Callable[[], object]) -> None:
    """Plain-text tokens from before email_tokens.rb are encrypted by ``seed``, and still read."""
    plain = made_up_tokens()
    store_in_plain_text(run, channel, plain)
    assert json.loads(stored(run, channel)) == plain
    assert read_back(run, "rails", channel) == plain

    seed()

    assert_stored_encrypted(run, channel, plain)
    assert read_back(run, "rails", channel) == plain
