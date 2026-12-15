"""Messenger against the real local stack, with no call to Meta.

Chatwoot calls Meta when it subscribes a Page (creating a Messenger inbox),
unsubscribes one (deleting it) and sends an outgoing message that did not
come from Meta. So these tests make a Messenger inbox in a ``rails runner``
process whose subscribe and unsubscribe do nothing, attach no bot to it, and
create only incoming messages and echoes, which carry Meta's message id and so
are never sent (``Base::SendOnChannelService#invalid_message?``). What the bot
does with each message is tested over the fake Chatwoot in
``tests/chatwoot/test_messenger.py``; these check the seed and that Chatwoot
v4.20.3 reports a Messenger conversation the way that fake does.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from collections.abc import Iterator

import httpx
import pytest

from inbox_core.chatwoot.api import ChatwootApi
from tests.e2e.stack import CHATWOOT, rails, read_env, stack

APP_ID = "1234567890"
APP_SECRET = "example-app-secret-" + "0" * 12
VERIFY_TOKEN = "example-verify-token"
SETTINGS = {
    "FB_APP_ID": APP_ID,
    "FB_APP_SECRET": APP_SECRET,
    "FB_VERIFY_TOKEN": VERIFY_TOKEN,
    "FACEBOOK_API_VERSION": "v24.0",
}
NO_META = """
Channel::FacebookPage.class_eval do
  def subscribe; end
  def unsubscribe; end
end
"""


def ruby_json(script: str) -> object:
    """The last line ``script`` prints, read as JSON (Chatwoot logs before it)."""
    return json.loads(rails(script).strip().splitlines()[-1])


@pytest.fixture(scope="module")
def seeded() -> Iterator[None]:
    stack("seed", env=SETTINGS)
    yield
    # Leave the stack as up left it: no Messenger settings.
    rails(
        "InstallationConfig.where(name: %w[FB_APP_ID FB_APP_SECRET FB_VERIFY_TOKEN])"
        ".find_each { |c| c.update!(value: '') }; GlobalConfig.clear_cache"
    )


def test_the_seed_puts_the_settings_where_chatwoot_reads_them(seeded: None) -> None:
    loaded = ruby_json(
        "puts %w[FB_APP_ID FB_VERIFY_TOKEN FACEBOOK_API_VERSION "
        "ENABLE_MESSENGER_CHANNEL_HUMAN_AGENT].to_h { |k| [k, GlobalConfigService.load(k, nil)] }"
        ".merge('secret' => GlobalConfigService.load('FB_APP_SECRET', '') == "
        f"'{APP_SECRET}').to_json"
    )
    assert loaded == {
        "FB_APP_ID": APP_ID,
        "FB_VERIFY_TOKEN": VERIFY_TOKEN,
        "FACEBOOK_API_VERSION": "v24.0",
        "ENABLE_MESSENGER_CHANNEL_HUMAN_AGENT": False,
        "secret": True,
    }


def test_the_messenger_webhook_checks_meta_signatures_with_the_seeded_secret(
    seeded: None,
) -> None:
    # What Meta sends to https://<chat host>/bot, for a Page Chatwoot does not have.
    body = json.dumps(
        {"object": "page", "entry": [{"id": "999000999", "time": 1, "messaging": []}]}
    ).encode()

    def post(secret: str) -> int:
        sha1 = hmac.new(secret.encode(), body, hashlib.sha1).hexdigest()
        sha256 = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        headers = {
            "Content-Type": "application/json",
            "X-Hub-Signature": f"sha1={sha1}",
            "X-Hub-Signature-256": f"sha256={sha256}",
        }
        return httpx.post(f"{CHATWOOT}/bot", content=body, headers=headers).status_code

    assert post(APP_SECRET) == 200
    assert post("another-secret") == 400


def test_the_seed_attaches_the_bot_to_a_messenger_inbox(seeded: None) -> None:
    tag = secrets.token_hex(4)
    made = ruby_json(
        NO_META
        + f"""
account = Account.first
page = Channel::FacebookPage.create!(account: account, page_id: 'e2e-page-{tag}',
                                     page_access_token: 'fake', user_access_token: 'fake')
inbox = Inbox.create!(account: account, name: 'E2E Messenger {tag}', channel: page)
puts({{ inbox: inbox.id }}.to_json)
"""
    )
    assert isinstance(made, dict)
    inbox = made["inbox"]
    try:
        stack("seed", env=SETTINGS)
        attached = ruby_json(
            f"puts AgentBotInbox.where(inbox_id: {inbox}).map {{ |a| a.agent_bot.name }}.to_json"
        )
        assert attached == ["Library assistant"]
        members = ruby_json(
            f"puts InboxMember.where(inbox_id: {inbox}).map {{ |m| m.user.email }}.to_json"
        )
        assert members == ["admin@brambleford.example"]
    finally:
        rails(NO_META + f"Inbox.find({inbox}).destroy!")


def test_the_seed_keeps_to_the_website_inbox_when_a_messenger_inbox_has_its_name(
    seeded: None, tokens: dict[str, str]
) -> None:
    # A Page connected for the organisation is named after it, as the website
    # inbox is. In a database restored from a dump the Messenger inbox's row can
    # come first, which a rewrite of the table reproduces here.
    widget = int(tokens["CHATWOOT_INBOX_ID"])
    tag = secrets.token_hex(4)
    made = ruby_json(
        NO_META
        + f"""
account = Account.find({int(tokens["CHATWOOT_ACCOUNT_ID"])})
page = Channel::FacebookPage.create!(account: account, page_id: 'e2e-page-{tag}',
                                     page_access_token: 'fake', user_access_token: 'fake')
inbox = Inbox.create!(account: account, name: account.name, channel: page)
Inbox.find({widget}).touch
ActiveRecord::Base.connection.execute('VACUUM FULL inboxes')
puts({{ inbox: inbox.id, first: account.inboxes.find_by(name: account.name).id }}.to_json)
"""
    )
    assert isinstance(made, dict)
    inbox = made["inbox"]
    try:
        # A lookup by name alone now finds the Messenger inbox.
        assert made["first"] == inbox
        stack("seed", env=SETTINGS)
        assert read_env("tokens.env")["CHATWOOT_INBOX_ID"] == str(widget)
        found = ruby_json(
            f"puts Inbox.where(id: [{widget}, {inbox}]).order(:id)"
            ".map { |i| [i.channel_type, i.name == i.account.name] }.to_json"
        )
        assert found == [["Channel::WebWidget", True], ["Channel::FacebookPage", True]]
    finally:
        rails(NO_META + f"Inbox.find({inbox}).destroy!")


@pytest.fixture
def messenger(tokens: dict[str, str]) -> Iterator[tuple[ChatwootApi, dict[str, int]]]:
    """A Messenger conversation holding a photo with no text, and no bot attached."""
    tag = secrets.token_hex(4)
    made = ruby_json(
        NO_META
        + f"""
account = Account.find({int(tokens["CHATWOOT_ACCOUNT_ID"])})
page = Channel::FacebookPage.create!(account: account, page_id: 'e2e-page-{tag}',
                                     page_access_token: 'fake', user_access_token: 'fake')
inbox = Inbox.create!(account: account, name: 'E2E Messenger {tag}', channel: page)
contact = account.contacts.create!(name: 'Example Visitor')
link = ContactInbox.create!(contact: contact, inbox: inbox, source_id: 'e2e-psid-{tag}')
conversation = Conversation.create!(account: account, inbox: inbox, contact: contact,
                                    contact_inbox: link, status: :pending)
photo = conversation.messages.create!(account: account, inbox: inbox, message_type: :incoming,
                                      sender: contact, content: nil, source_id: 'm-{tag}-1')
photo.attachments.create!(account_id: account.id, file_type: :fallback,
                          external_url: 'https://example.com/photo.jpg')
puts({{ inbox: inbox.id, conversation: conversation.display_id, photo: photo.id,
        conversation_pk: conversation.id }}.to_json)
"""
    )
    assert isinstance(made, dict)
    transport = httpx.HTTPTransport()
    api = ChatwootApi(
        CHATWOOT,
        int(tokens["CHATWOOT_ACCOUNT_ID"]),
        tokens["CHATWOOT_ADMIN_TOKEN"],
        transport=transport,
    )
    yield api, made
    transport.close()
    rails(NO_META + f"Inbox.find({made['inbox']}).destroy!")


def test_a_photo_with_no_text_is_reported_with_its_attachment(
    messenger: tuple[ChatwootApi, dict[str, int]],
) -> None:
    api, made = messenger
    facts = api.get_conversation(made["conversation"])
    assert facts.channel == "Channel::FacebookPage"
    assert facts.can_reply is True
    assert facts.latest is not None
    assert (facts.latest.id, facts.latest.message_type, facts.latest.sender_type) == (
        made["photo"],
        "incoming",
        "Contact",
    )
    assert (facts.latest.content, facts.latest.attachments) == ("", 1)


def test_a_reply_from_meta_business_suite_is_an_echo_with_no_sender(
    messenger: tuple[ChatwootApi, dict[str, int]],
) -> None:
    api, made = messenger
    # As Messages::Facebook::MessageBuilder records Meta's echo of a reply
    # typed in Meta Business Suite: outgoing, no sender, Meta's message id.
    echo = ruby_json(
        f"""
conversation = Conversation.find({made["conversation_pk"]})
echo = conversation.messages.create!(account: conversation.account, inbox: conversation.inbox,
                                     message_type: :outgoing, sender: nil, content: 'We will call',
                                     source_id: 'echo-{secrets.token_hex(4)}', status: :delivered,
                                     content_attributes: {{ external_echo: true }})
puts({{ id: echo.id }}.to_json)
"""
    )
    assert isinstance(echo, dict)
    latest = api.get_conversation(made["conversation"]).latest
    assert latest is not None
    assert (latest.id, latest.message_type, latest.sender_type, latest.external_echo) == (
        echo["id"],
        "outgoing",
        "",
        True,
    )


def test_chatwoot_closes_the_reply_window_24_hours_after_the_visitors_last_message(
    messenger: tuple[ChatwootApi, dict[str, int]],
) -> None:
    api, made = messenger
    rails(f"Message.find({made['photo']}).update_columns(created_at: 23.hours.ago)")
    assert api.get_conversation(made["conversation"]).can_reply is True
    rails(f"Message.find({made['photo']}).update_columns(created_at: 25.hours.ago)")
    assert api.get_conversation(made["conversation"]).can_reply is False
