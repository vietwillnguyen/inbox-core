"""The disclosure line on Messenger, Instagram and the website chat, over a fake Chatwoot."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from inbox_core.chatwoot.meta import INSTAGRAM_BYTES
from inbox_core.handlers import GenerationRequest
from tests.chatwoot.conftest import Stack, build_stack, message_payload

DISCLOSURE = "You are talking to the Brambleford Tool Library bot."
QUESTION = "What are your opening hours?"
CHANNELS = ("Channel::FacebookPage", "Channel::Instagram", "Channel::WebWidget")


def disclosing(tmp_path: Path) -> Path:
    """The worked example's configuration with a disclosure line."""
    from inbox_core.examples.demo import EXAMPLE_DIR

    text = (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
    assert "\n[delivery.holding]\n" in text
    tables = f'[delivery.disclosure]\nen = "{DISCLOSURE}"\n\n[delivery.holding]\n'
    path = tmp_path / "client-disclosing.toml"
    path.write_text(text.replace("[delivery.holding]\n", tables, 1), encoding="utf-8")
    return path


@dataclass
class Fixed:
    """A generator that always writes the same answer."""

    text: str
    name: str = "fixed"

    def generate(self, request: GenerationRequest) -> str:
        return self.text


def visitor_asks(stack: Stack, conversation_id: int, message_id: int, channel: str) -> None:
    if conversation_id not in stack.chatwoot.conversations:
        stack.chatwoot.conversation(conversation_id, channel=channel)
    stack.chatwoot.message(message_id, conversation_id, QUESTION)
    stack.webhook(message_payload(conversation_id, message_id, QUESTION))


@pytest.mark.parametrize("channel", CHANNELS)
def test_the_first_reply_on_each_channel_says_it_and_the_next_does_not(
    tmp_path: Path, channel: str
) -> None:
    stack = build_stack(
        tmp_path, env={"INBOX_CORE_CONFIG": str(disclosing(tmp_path))}, generator=Fixed("Hi.")
    )
    stack.chatwoot.records_sends = True
    visitor_asks(stack, 40, 600, channel)
    visitor_asks(stack, 40, 601, channel)
    assert [r.decision for r in stack.audit.records] == ["answered", "answered"]
    assert stack.chatwoot.public_messages(40) == [f"{DISCLOSURE}\n\nHi.", "Hi."]
    stack.parts.store.close()


def test_on_instagram_the_line_counts_against_the_byte_limit(tmp_path: Path) -> None:
    sentence = "The library lends tools to its members every week. "
    answer = (sentence * (INSTAGRAM_BYTES // len(sentence))).strip()
    assert len(answer.encode()) <= INSTAGRAM_BYTES < len(f"{DISCLOSURE}\n\n{answer}".encode())
    stack = build_stack(
        tmp_path, env={"INBOX_CORE_CONFIG": str(disclosing(tmp_path))}, generator=Fixed(answer)
    )
    stack.chatwoot.records_sends = True
    visitor_asks(stack, 40, 600, "Channel::Instagram")
    parts = stack.chatwoot.public_messages(40)
    assert len(parts) == 2
    assert all(len(part.encode()) <= INSTAGRAM_BYTES for part in parts)
    assert parts[0].startswith(f"{DISCLOSURE}\n\n")
    assert " ".join(parts) == f"{DISCLOSURE}\n\n{answer}"
    stack.parts.store.close()
