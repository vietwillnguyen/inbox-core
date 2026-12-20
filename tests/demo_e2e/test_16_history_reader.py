"""The history reader: the dedicated agent a client that reads the conversation so far gets.

A bot's token may not list a conversation's messages, so a client whose
client.toml sets ``[history]`` needs another token (docs/chatwoot.md, "Reading
the conversation so far"). The seed then makes one dedicated agent for the
client's account: an agent, never an administrator, a member of exactly the
inboxes the bot answers, always offline so auto-assignment never gives it a
conversation, and asking for no notification. Its token is what demo.sh hands
the service as CHATWOOT_HISTORY_TOKEN. A client without ``[history]`` gets no
reader, and a client that stops reading history loses the reader and its token.

The bundled shop reads no history, so the seed runs here on a copy of the shop
that does, then on the shop itself again, which every later test runs on.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.demo_e2e.bundle import DEPLOY, Visitor, rails, read_env, run_demo, until

READERS = "User.where('email LIKE ?', 'history-reader-%@inbox-core.invalid')"


def ruby_json(script: str) -> Any:
    """The last line ``script`` prints, read as JSON (Chatwoot logs before it)."""
    return json.loads(rails(script).strip().splitlines()[-1])


def digest(token: str) -> str:
    """How a token is compared inside Chatwoot, so it never reaches a command line."""
    return hashlib.sha256(token.encode()).hexdigest()


def reader_facts(account_id: int) -> dict[str, Any]:
    """The reader of this account as Chatwoot holds it, beside the bot's inboxes."""
    facts: dict[str, Any] = ruby_json(
        f"""
account = Account.find({account_id})
reader = User.find_by!(email: "history-reader-#{{account.id}}@inbox-core.invalid")
member = AccountUser.find_by!(account: account, user: reader)
setting = NotificationSetting.find_by!(account: account, user: reader)
bot_inboxes = AgentBotInbox.where(inbox_id: account.inboxes.ids, status: :active).pluck(:inbox_id)
puts({{
  type: reader.type,
  role: member.role,
  availability: member.availability,
  auto_offline: member.auto_offline,
  email_flags: setting.email_flags,
  push_flags: setting.push_flags,
  inboxes: reader.inbox_members.pluck(:inbox_id).sort,
  bot_inboxes: bot_inboxes.sort,
  token: Digest::SHA256.hexdigest(reader.access_token.token)
}}.to_json)
"""
    )
    return facts


def messages_status(bundle: dict[str, str], token: str, display_id: int) -> int:
    """The status Chatwoot answers ``token`` with for a conversation's messages."""
    response = httpx.get(
        f"{bundle['CHAT_ORIGIN']}/api/v1/accounts/{bundle['CHATWOOT_ACCOUNT_ID']}"
        f"/conversations/{display_id}/messages",
        headers={"api_access_token": token},
        timeout=20,
    )
    return response.status_code


@pytest.fixture
def history_client(tmp_path: Path) -> Path:
    """The bundled shop, reading the last six messages of each conversation."""
    shop = DEPLOY / "client"
    shutil.copy(shop / "knowledge.md", tmp_path / "knowledge.md")
    config = (shop / "client.toml").read_text(encoding="utf-8")
    (tmp_path / "client.toml").write_text("[history]\nturns = 6\n\n" + config, encoding="utf-8")
    return tmp_path


@pytest.fixture
def other_inbox(bundle: dict[str, str]) -> Iterator[dict[str, int]]:
    """An inbox the bot does not answer, with one conversation in it."""
    made: dict[str, int] = ruby_json(
        f"""
account = Account.find({bundle["CHATWOOT_ACCOUNT_ID"]})
channel = Channel::Api.create!(account: account)
inbox = Inbox.create!(account: account, name: 'Not the assistant', channel: channel)
contact = account.contacts.create!(name: 'e2e-history-reader')
link = ContactInbox.create!(contact: contact, inbox: inbox, source_id: SecureRandom.uuid)
conversation = Conversation.create!(account: account, inbox: inbox, contact: contact,
                                    contact_inbox: link)
puts({{ inbox: inbox.id, contact: contact.id, conversation: conversation.id,
        display_id: conversation.display_id }}.to_json)
"""
    )
    yield made
    rails(
        f"Conversation.find_by(id: {made['conversation']})&.destroy!; "
        f"Contact.find_by(id: {made['contact']})&.destroy!; "
        f"Inbox.find_by(id: {made['inbox']})&.destroy!"
    )


def test_the_shop_has_no_history_reader_and_the_service_no_token(bundle: dict[str, str]) -> None:
    assert "CHATWOOT_HISTORY_TOKEN" not in read_env("tokens.env")
    assert "CHATWOOT_HISTORY_TOKEN" not in read_env("service.env")
    assert ruby_json(f"puts({READERS}.count)") == 0


def test_a_client_reading_history_gets_a_dedicated_reader_and_loses_it_when_it_stops(
    bundle: dict[str, str],
    visitor: Callable[[], Visitor],
    history_client: Path,
    other_inbox: dict[str, int],
) -> None:
    person = visitor()
    person.say("What are your opening hours?")
    until(person.replies)
    assert person.conversation_id is not None
    account_id = int(bundle["CHATWOOT_ACCOUNT_ID"])

    try:
        run_demo("seed", env={"DEMO_CLIENT_DIR": str(history_client)})
        token = read_env("tokens.env")["CHATWOOT_HISTORY_TOKEN"]
        assert token not in {bundle["CHATWOOT_BOT_TOKEN"], bundle["CHATWOOT_ADMIN_TOKEN"]}
        facts = reader_facts(account_id)
        assert facts["token"] == digest(token)
        assert facts["type"] is None
        assert facts["role"] == "agent"
        assert facts["availability"] == "offline"
        assert facts["auto_offline"] is True
        assert (facts["email_flags"], facts["push_flags"]) == (0, 0)
        assert facts["inboxes"] == facts["bot_inboxes"]
        assert int(bundle["CHATWOOT_INBOX_ID"]) in facts["inboxes"]
        assert other_inbox["inbox"] not in facts["inboxes"]
        assert messages_status(bundle, token, person.conversation_id) == 200
        assert messages_status(bundle, token, other_inbox["display_id"]) != 200

        # Run again, the reader and its token stay as they are.
        run_demo("seed", env={"DEMO_CLIENT_DIR": str(history_client)})
        assert read_env("tokens.env")["CHATWOOT_HISTORY_TOKEN"] == token
        assert ruby_json(f"puts({READERS}.count)") == 1
    finally:
        run_demo("seed")

    assert "CHATWOOT_HISTORY_TOKEN" not in read_env("tokens.env")
    assert ruby_json(f"puts({READERS}.count)") == 0
    assert messages_status(bundle, token, person.conversation_id) == 401
    assert read_env("tokens.env")["CHATWOOT_BOT_TOKEN"] == bundle["CHATWOOT_BOT_TOKEN"]
