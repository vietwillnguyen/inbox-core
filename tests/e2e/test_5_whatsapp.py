"""WhatsApp (Cloud API) against the real local stack, with no call to Meta.

Chatwoot calls Meta when a ``Channel::Whatsapp`` is created (it validates the
credentials, syncs templates and registers the webhook) and destroyed, and
when it sends an outgoing message that did not come from Meta. So these tests
make the inbox in a ``rails runner`` process whose Meta calls do nothing,
attach no bot to it, and create only incoming messages and echoes, as
``Whatsapp::IncomingMessageBaseService`` records them (Chatwoot's own
placeholder text and ``is_unsupported`` for a message Meta could not render,
``external_echo`` for a reply typed in the WhatsApp Business app). What the bot
does with each message is tested over the fake Chatwoot in
``tests/chatwoot/test_whatsapp.py``; these check the seed and that Chatwoot
v4.20.3 reports a WhatsApp conversation the way that fake does.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Iterator

import httpx
import pytest

from inbox_core.chatwoot.api import ChatwootApi
from tests.e2e.stack import CHATWOOT, rails, read_env, stack

NO_META = """
Channel::Whatsapp.class_eval do
  def validate_provider_config; end
  def sync_templates; end
  def setup_webhooks(*); end
  def teardown_webhooks; end
end
"""
PLACEHOLDER = "This message is unavailable."


def ruby_json(script: str) -> object:
    """The last line ``script`` prints, read as JSON (Chatwoot logs before it)."""
    return json.loads(rails(script).strip().splitlines()[-1])


def make_inbox(account: int, tag: str, number: int) -> str:
    """Ruby that creates a WhatsApp Cloud inbox, as Chatwoot's manual setup does."""
    return f"""
account = Account.find({account})
channel = Channel::Whatsapp.create!(
  account: account, phone_number: '+6125550{number:04d}', provider: 'whatsapp_cloud',
  provider_config: {{ 'api_key' => 'fake', 'phone_number_id' => 'e2e-{tag}',
                      'business_account_id' => 'e2e-waba-{tag}', 'app_secret' => 'e2e-secret' }})
inbox = Inbox.create!(account: account, name: 'E2E WhatsApp {tag}', channel: channel)
"""


@pytest.fixture(scope="module")
def seeded() -> None:
    stack("seed")


def test_the_seed_attaches_the_bot_to_a_whatsapp_inbox_and_prints_its_id(
    seeded: None, tokens: dict[str, str]
) -> None:
    tag = secrets.token_hex(4)
    made = ruby_json(
        NO_META
        + make_inbox(int(tokens["CHATWOOT_ACCOUNT_ID"]), tag, 1)
        + "puts({ inbox: inbox.id }.to_json)"
    )
    assert isinstance(made, dict)
    inbox = made["inbox"]
    try:
        stack("seed")
        attached = ruby_json(
            f"puts AgentBotInbox.where(inbox_id: {inbox}).map {{ |a| a.agent_bot.name }}.to_json"
        )
        assert attached == ["Library assistant"]
        members = ruby_json(
            f"puts InboxMember.where(inbox_id: {inbox}).map {{ |m| m.user.email }}.to_json"
        )
        assert members == ["admin@brambleford.example"]
        assert str(inbox) in read_env("tokens.env")["CHATWOOT_WHATSAPP_INBOX_IDS"].split(",")
    finally:
        rails(NO_META + f"Inbox.find({inbox}).destroy!")


@pytest.fixture
def whatsapp(tokens: dict[str, str]) -> Iterator[tuple[ChatwootApi, dict[str, int]]]:
    """A WhatsApp conversation, and no bot attached."""
    tag = secrets.token_hex(4)
    # Chatwoot keeps one contact per phone number and one channel per business number.
    number = 1000 + secrets.randbelow(9000)
    made = ruby_json(
        NO_META
        + make_inbox(int(tokens["CHATWOOT_ACCOUNT_ID"]), tag, number)
        + f"""
contact = account.contacts.create!(name: 'Example Customer', phone_number: '+61255510{number}')
link = ContactInbox.create!(contact: contact, inbox: inbox, source_id: '61255510{number}')
conversation = Conversation.create!(account: account, inbox: inbox, contact: contact,
                                    contact_inbox: link, status: :pending)
puts({{ inbox: inbox.id, conversation: conversation.display_id,
        conversation_pk: conversation.id, contact: contact.id }}.to_json)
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
    rails(
        NO_META + f"Inbox.find({made['inbox']}).destroy!; Contact.find({made['contact']}).destroy!"
    )


def incoming(made: dict[str, int], body: str) -> dict[str, int]:
    """Ruby: an incoming message as Whatsapp::IncomingMessageBaseService builds it."""
    found = ruby_json(
        f"""
conversation = Conversation.find({made["conversation_pk"]})
message = conversation.messages.create!(account: conversation.account, inbox: conversation.inbox,
                                        message_type: :incoming, sender: conversation.contact,
                                        source_id: 'wamid-{secrets.token_hex(4)}', {body})
puts({{ id: message.id }}.to_json)
"""
    )
    assert isinstance(found, dict)
    return found


def test_a_message_meta_could_not_render_arrives_with_chatwoots_placeholder(
    whatsapp: tuple[ChatwootApi, dict[str, int]],
) -> None:
    api, made = whatsapp
    sent = incoming(
        made, f"content: '{PLACEHOLDER}', content_attributes: {{ is_unsupported: true }}"
    )
    facts = api.get_conversation(made["conversation"])
    assert facts.channel == "Channel::Whatsapp"
    assert facts.latest is not None
    assert facts.latest.id == sent["id"]
    # Chatwoot's words are not the customer's, and the message is something to look at.
    assert (facts.latest.content, facts.latest.attachments) == ("", 1)


def test_a_flow_reply_arrives_with_chatwoots_text(
    whatsapp: tuple[ChatwootApi, dict[str, int]],
) -> None:
    api, made = whatsapp
    incoming(
        made,
        "content: 'Submitted a flow response', content_attributes: "
        "{ whatsapp_flow_response: { name: 'intake', body: 'Sent' } }",
    )
    latest = api.get_conversation(made["conversation"]).latest
    assert latest is not None
    assert (latest.content, latest.attachments) == ("", 1)


def test_a_shared_contact_card_is_something_to_look_at_not_a_question(
    whatsapp: tuple[ChatwootApi, dict[str, int]],
) -> None:
    api, made = whatsapp
    sent = incoming(made, "content: 'Example Neighbour'")
    rails(
        f"""
message = Message.find({sent["id"]})
message.attachments.create!(account_id: message.account_id, file_type: :contact,
                            fallback_title: '+61255500003')
"""
    )
    latest = api.get_conversation(made["conversation"]).latest
    assert latest is not None
    assert (latest.content, latest.attachments) == ("", 1)


def test_a_reply_from_the_whatsapp_business_app_is_an_echo_with_no_sender(
    whatsapp: tuple[ChatwootApi, dict[str, int]],
) -> None:
    api, made = whatsapp
    # As the echo Whatsapp::IncomingMessageBaseService records for a reply typed in the
    # WhatsApp Business app: outgoing, no sender, external_echo, delivered.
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


def test_chatwoot_closes_the_reply_window_24_hours_after_the_customers_last_message(
    whatsapp: tuple[ChatwootApi, dict[str, int]],
) -> None:
    api, made = whatsapp
    sent = incoming(made, "content: 'When do you open?'")
    rails(f"Message.find({sent['id']}).update_columns(created_at: 23.hours.ago)")
    assert api.get_conversation(made["conversation"]).can_reply is True
    rails(f"Message.find({sent['id']}).update_columns(created_at: 25.hours.ago)")
    assert api.get_conversation(made["conversation"]).can_reply is False
