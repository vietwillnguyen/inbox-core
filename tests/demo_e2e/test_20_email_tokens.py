"""A Gmail inbox's sign-in tokens, as the demo bundle's Chatwoot keeps them.

Intent and checks: ``tests/email_tokens.py``, shared with the local stack's
suite. The bundle mounts ``email_tokens.rb`` into its own Chatwoot containers
(``deploy/demo/compose.yaml``), and ``demo.sh seed`` runs the seed ``demo.sh up``
runs.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests import email_tokens
from tests.demo_e2e.bundle import compose, demo


def run(container: str, ruby: str) -> str:
    return compose("exec", "-T", container, "bundle", "exec", "rails", "runner", ruby, timeout=240)


@pytest.fixture
def channel(bundle: dict[str, str]) -> Iterator[int]:
    made = email_tokens.make_gmail_channel(run, int(bundle["CHATWOOT_ACCOUNT_ID"]))
    yield made
    email_tokens.remove_channel(run, made)


def test_a_gmail_inboxs_tokens_are_stored_encrypted_and_read_back_by_chatwoot(
    channel: int,
) -> None:
    email_tokens.check_a_new_channel(run, channel)


def test_tokens_stored_before_in_plain_text_are_encrypted_by_the_seed(channel: int) -> None:
    email_tokens.check_the_seed_encrypts_plain_text(run, channel, lambda: demo("seed"))
