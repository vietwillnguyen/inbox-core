"""The smoke test's Messenger and Instagram checks on the running bundle, with no word to Meta.

The bundle has no Meta page of its own. This module gives its Chatwoot a
Messenger page and an Instagram account with made-up ids and tokens (only the
call that subscribes each to Meta's webhooks is stubbed, in that one ``rails
runner``), a made-up Meta app secret, and the bot on both, as the seed does
for a connected inbox. Chatwoot, its Sidekiq and the service then run as
deployed, with deploy/chatwoot/check_traffic.rb loaded as on the live host.

Had Chatwoot called Meta with those tokens, Meta would have refused them: the
Messenger profile lookup would count an authorization error, the Instagram
one would leave no contact, and each reply would be marked failed. So a reply
still marked sent, with no Meta message id and no error, from a contact named
after its check id, on inboxes with no authorization error, is a reply no one
outside Chatwoot was sent.
"""

from __future__ import annotations

import importlib.util
import json
import os
import secrets
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest

from tests.demo_e2e.bundle import (
    DEPLOY,
    LOCAL,
    Visitor,
    audit_for,
    project,
    rails,
    read_env,
    refill_message_limit,
    run_demo,
    save_settings_table,
    settings_table,
    until,
)

SECRET = "e2e-channel-check-app-secret"
PAGE_ID = str(100_000_000_000_000 + secrets.randbelow(10**12))
INSTAGRAM_ID = str(17_841_400_000_000_000 + secrets.randbelow(10**12))
MESSENGER_NAME = "E2E Messenger"
INSTAGRAM_NAME = "e2e.instagram"
NO_META = """
Channel::FacebookPage.class_eval do
  def subscribe; end
  def unsubscribe; end
end
Channel::Instagram.class_eval do
  def subscribe; end
  def subscribe!; end
  def unsubscribe; end
end
"""


def ruby_json(script: str) -> Any:
    """The last line ``script`` prints, read as JSON (Chatwoot logs before it)."""
    return json.loads(rails(script).strip().splitlines()[-1])


def check_leftovers() -> dict[str, int]:
    """How many contacts, and links to an inbox, are named as the smoke test names its own."""
    counts: dict[str, int] = ruby_json(
        "puts({ links: ContactInbox.where('source_id LIKE ?', 'inbox-core-check-%').count,"
        " contacts: Contact.where('name LIKE ?', 'inbox-core-check-%').count }.to_json)"
    )
    return counts


def load_smoke() -> ModuleType:
    spec = importlib.util.spec_from_file_location("demo_smoke", DEPLOY / "smoke.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


smoke = load_smoke()


@pytest.fixture(scope="module")
def meta_inboxes(bundle: dict[str, str]) -> Iterator[dict[str, Any]]:
    """A Messenger page and an Instagram account answered by the bot, and the app secret."""
    made = ruby_json(
        NO_META
        + f"""
account = Account.find({int(bundle["CHATWOOT_ACCOUNT_ID"])})
config = InstallationConfig.find_or_initialize_by(name: 'FB_APP_SECRET')
previous = config.new_record? ? nil : config.value
config.value = '{SECRET}'
config.locked = false if config.new_record?
config.save!
GlobalConfig.clear_cache
bot = AgentBotInbox.find_by!(inbox_id: {int(bundle["CHATWOOT_INBOX_ID"])}).agent_bot
page = Channel::FacebookPage.create!(account: account, page_id: '{PAGE_ID}',
                                     page_access_token: 'e2e-fake', user_access_token: 'e2e-fake')
messenger = Inbox.create!(account: account, name: '{MESSENGER_NAME}', channel: page)
ig = Channel::Instagram.create!(account: account, instagram_id: '{INSTAGRAM_ID}',
                                access_token: 'e2e-fake', expires_at: 60.days.from_now)
instagram = account.inboxes.create!(account: account, channel: ig, name: '{INSTAGRAM_NAME}')
[messenger, instagram].each do |inbox|
  AgentBotInbox.create!(account: account, inbox: inbox, agent_bot: bot)
end
puts({{ messenger: messenger.id, instagram: instagram.id, previous: previous }}.to_json)
"""
    )
    yield made
    rails(
        NO_META
        + f"""
Inbox.where(id: [{made["messenger"]}, {made["instagram"]}]).each(&:destroy!)
config = InstallationConfig.find_by(name: 'FB_APP_SECRET')
previous = {"nil" if made["previous"] is None else json.dumps(made["previous"])}
previous.nil? ? config&.destroy! : config.update!(value: previous)
GlobalConfig.clear_cache
"""
    )


def test_the_smoke_test_asks_on_messenger_and_instagram_and_leaves_nothing_behind(
    bundle: dict[str, str], meta_inboxes: dict[str, Any]
) -> None:
    refill_message_limit(bundle)
    # Other tests leave their own check-named visitors (test_7's), so what the
    # smoke test leaves is the difference its run makes.
    before = check_leftovers()
    # Chatwoot takes an Instagram webhook signed with any Meta secret it has;
    # the smoke test signs as the seed configures it (Instagram Login here).
    done = run_demo(
        "smoke", check=False, env={"FB_APP_SECRET": SECRET, "INSTAGRAM_APP_SECRET": SECRET}
    )
    lines = done.stdout.splitlines()
    assert done.returncode == 0, done.stdout
    for channel in (f"Messenger ({MESSENGER_NAME})", f"Instagram ({INSTAGRAM_NAME})"):
        for check in (
            "Chatwoot takes the signed webhook",
            "the question is answered",
            "the answer says what the client's [smoke] table expects",
            "the audit record keeps the answer's sources",
            "the conversation is in Chatwoot's inbox with the question and the reply",
            "the check's conversation and contact are deleted",
        ):
            assert f"ok   {channel}: {check}" in lines, done.stdout
    assert check_leftovers() == before


# The shop's own question, then one more: the [smoke] table's two forms together.
SECOND_QUESTION = """
[[smoke.questions]]
question = "Where is the shop?"
answer_contains = ["Lantern Row"]
"""


def run_smoke_with(
    bundle: dict[str, str], client_toml: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """smoke.py on the running bundle, as demo.sh smoke runs it.

    It asks the questions the running service knows; ``client_toml`` is only its fallback
    and where it reads the delivery mode.
    """
    mode = (
        read_env("service.env").get("INBOX_CORE_MODE", "")
        if (LOCAL / "service.env").exists()
        else ""
    )
    return subprocess.run(  # noqa: S603 - our own script
        [  # noqa: S607
            "python3",
            str(DEPLOY / "smoke.py"),
            "--page",
            bundle["PAGE_ORIGIN"],
            "--chat",
            bundle["CHAT_ORIGIN"],
            "--bot",
            bundle["BOT_ORIGIN"],
            "--website-token",
            bundle["CHATWOOT_WEBSITE_TOKEN"],
            "--mode",
            mode,
            "--client-toml",
            str(client_toml),
            "--account-id",
            bundle["CHATWOOT_ACCOUNT_ID"],
            "--inbox-id",
            bundle["CHATWOOT_INBOX_ID"],
            "--compose-project",
            project(),
            "--compose-env-file",
            str(LOCAL / "bundle.env"),
        ],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
        env={**os.environ, "CHATWOOT_ADMIN_TOKEN": bundle["CHATWOOT_ADMIN_TOKEN"], **env},
    )


def publish_smoke(smoke_table: dict[str, Any]) -> dict[str, Any]:
    """Save ``smoke_table`` as the service's newest settings version; the table it replaced.

    The channel check asks the questions the running service knows, so a test that
    wants other questions has to give the service another version of its settings.
    """
    previous: dict[str, Any] = save_settings_table("smoke", smoke_table, "known questions")
    return previous


def test_every_smoke_question_is_asked_on_every_channel_and_leaves_nothing_behind(
    bundle: dict[str, str], meta_inboxes: dict[str, Any]
) -> None:
    two = tomllib.loads((DEPLOY / "client" / "client.toml").read_text() + SECOND_QUESTION)
    refill_message_limit(bundle)
    before = check_leftovers()
    previous = publish_smoke(two["smoke"])
    try:
        done = run_smoke_with(
            bundle,
            DEPLOY / "client" / "client.toml",
            {"FB_APP_SECRET": SECRET, "INSTAGRAM_APP_SECRET": SECRET},
        )
    finally:
        publish_smoke(previous)
    lines = done.stdout.splitlines()
    assert done.returncode == 0, done.stdout
    assert "     asking the client's 2 questions on each channel" in lines
    for channel in ("website", f"Messenger ({MESSENGER_NAME})", f"Instagram ({INSTAGRAM_NAME})"):
        for number in (1, 2):
            for check in (
                "the question is answered",
                "the answer says what the client's [smoke] table expects",
                "the audit record keeps the answer's sources",
                "the check's conversation and contact are deleted",
            ):
                assert f"ok   {channel}, question {number}: {check}" in lines, done.stdout
    assert check_leftovers() == before


def test_without_the_app_secret_the_strict_meta_checks_fail_and_say_which_setting(
    meta_inboxes: dict[str, Any],
) -> None:
    done = run_demo("smoke", "--strict", check=False, env={"FB_APP_SECRET": ""})
    assert done.returncode == 1
    assert (
        f"FAIL Messenger ({MESSENGER_NAME}): a message can be sent the way Meta does"
        " (no FB_APP_SECRET in the settings)"
    ) in done.stdout.splitlines()


def test_a_wrongly_signed_webhook_is_refused(
    bundle: dict[str, str], meta_inboxes: dict[str, Any]
) -> None:
    inbox = smoke.Inbox(meta_inboxes["messenger"], MESSENGER_NAME, "Messenger", PAGE_ID)
    path, body = smoke.meta_webhook(inbox, smoke.CHECK_SENDER_PREFIX + "refused", "Hello?")
    response = httpx.post(
        f"{bundle['CHAT_ORIGIN']}{path}",
        content=body,
        headers={**smoke.signed("not-the-secret", body), "Content-Type": "application/json"},
        timeout=20,
    )
    assert response.status_code == 400


@pytest.mark.parametrize("channel", ["Messenger", "Instagram"])
def test_a_check_message_is_answered_in_chatwoot_without_a_word_to_meta(
    bundle: dict[str, str], meta_inboxes: dict[str, Any], channel: str
) -> None:
    inbox = (
        smoke.Inbox(meta_inboxes["messenger"], MESSENGER_NAME, "Messenger", PAGE_ID)
        if channel == "Messenger"
        else smoke.Inbox(meta_inboxes["instagram"], INSTAGRAM_NAME, "Instagram", INSTAGRAM_ID)
    )
    sender = smoke.CHECK_SENDER_PREFIX + secrets.token_hex(8)
    path, body = smoke.meta_webhook(inbox, sender, "What are your opening hours?")
    response = httpx.post(
        f"{bundle['CHAT_ORIGIN']}{path}",
        content=body,
        headers={**smoke.signed(SECRET, body), "Content-Type": "application/json"},
        timeout=20,
    )
    assert response.status_code == 200
    try:
        # Once the bot has replied and Sidekiq has nothing left to run (the
        # reply's SendReplyJob included), what Chatwoot holds of the conversation.
        facts = until(
            lambda: ruby_json(
                f"""
require 'sidekiq/api'
link = ContactInbox.find_by(source_id: '{sender}')
conversation = link && Conversation.find_by(contact_inbox_id: link.id)
replies = conversation ? conversation.messages.outgoing.where(private: false).to_a : []
# SidekiqAlive's own heartbeat is always scheduled: anything else is Chatwoot's.
settled = Sidekiq::Queue.all.sum(&:size).zero? && Sidekiq::Workers.new.size.zero? &&
          Sidekiq::RetrySet.new.size.zero? &&
          Sidekiq::ScheduledSet.new.all? {{ |job| job.display_class == 'SidekiqAlive::Worker' }}
puts((replies.empty? || !settled) ? 'null' : {{
  conversation: conversation.display_id, contact: link.contact.name,
  statuses: replies.map(&:status).uniq, meta_ids: replies.map(&:source_id).compact,
  errors: replies.map(&:external_error).compact,
  authorization_errors: link.inbox.channel.authorization_error_count,
  reconnect: link.inbox.channel.reauthorization_required?
}}.to_json)
"""
            ),
            timeout=120,
            every=2,
        )
        assert facts["contact"] == sender
        assert facts["statuses"] == ["sent"]
        assert facts["meta_ids"] == []
        assert facts["errors"] == []
        assert (facts["authorization_errors"], facts["reconnect"]) == (0, False)
        owner = smoke.Owner(
            bundle["CHAT_ORIGIN"],
            int(bundle["CHATWOOT_ACCOUNT_ID"]),
            bundle["CHATWOOT_ADMIN_TOKEN"],
        )
        replies = owner.replies(facts["conversation"])
        assert any("Tuesday" in reply for reply in replies), replies
    finally:
        rails(
            f"ContactInbox.where(source_id: '{sender}').each {{ |link| "
            "Conversation.where(contact_inbox_id: link.id).destroy_all }; "
            f"Contact.where(name: '{sender}').destroy_all"
        )


WHATSAPP_NUMBER = "+6125550" + str(1000 + secrets.randbelow(9000))
WHATSAPP_NO_META = """
Channel::Whatsapp.class_eval do
  def validate_provider_config; end
  def sync_templates; end
  def setup_webhooks(*); end
  def teardown_webhooks; end
end
"""


@pytest.fixture(scope="module")
def whatsapp_inbox(bundle: dict[str, str]) -> Iterator[dict[str, Any]]:
    """A WhatsApp Cloud inbox for a made-up business, answered by the bot, with Meta stubbed out."""
    made = ruby_json(
        WHATSAPP_NO_META
        + f"""
account = Account.find({int(bundle["CHATWOOT_ACCOUNT_ID"])})
bot = AgentBotInbox.find_by!(inbox_id: {int(bundle["CHATWOOT_INBOX_ID"])}).agent_bot
channel = Channel::Whatsapp.create!(
  account: account, phone_number: '{WHATSAPP_NUMBER}', provider: 'whatsapp_cloud',
  provider_config: {{ 'api_key' => 'e2e-fake', 'phone_number_id' => 'e2e-{secrets.token_hex(4)}',
                      'business_account_id' => 'e2e-waba', 'app_secret' => '{SECRET}' }})
inbox = Inbox.create!(account: account, name: 'E2E WhatsApp', channel: channel)
AgentBotInbox.create!(account: account, inbox: inbox, agent_bot: bot)
puts({{ inbox: inbox.id, phone_number_id: channel.provider_config['phone_number_id'] }}.to_json)
"""
    )
    yield made
    rails(WHATSAPP_NO_META + f"Inbox.find({made['inbox']}).destroy!")


def test_a_whatsapp_check_message_is_answered_in_chatwoot_without_a_word_to_meta(
    bundle: dict[str, str], whatsapp_inbox: dict[str, Any]
) -> None:
    refill_message_limit(bundle)
    # check_traffic.rb keeps a reply to a fictional number (+1 202 555 01NN) unsent.
    sender = smoke.FICTIONAL_NUMBER + f"{secrets.randbelow(100):02d}"
    name = smoke.CHECK_SENDER_PREFIX + secrets.token_hex(8)
    owner = smoke.Owner(
        bundle["CHAT_ORIGIN"], int(bundle["CHATWOOT_ACCOUNT_ID"]), bundle["CHATWOOT_ADMIN_TOKEN"]
    )
    # The smoke check signs with what Chatwoot's listing gives the administrator,
    # so the webhook is signed with that and not with SECRET directly.
    listed = owner.inboxes()
    assert isinstance(listed, list), listed
    (inbox,) = [found for found in listed if found.id == whatsapp_inbox["inbox"]]
    assert inbox.app_secret == SECRET
    path, body = smoke.whatsapp_webhook(inbox, sender, name, "What are your opening hours?")
    response = httpx.post(
        f"{bundle['CHAT_ORIGIN']}{path}",
        content=body,
        headers={**smoke.signed(inbox.app_secret, body), "Content-Type": "application/json"},
        timeout=20,
    )
    assert response.status_code == 200
    try:
        facts = until(
            lambda: ruby_json(
                f"""
require 'sidekiq/api'
link = ContactInbox.find_by(source_id: '{sender}', inbox_id: {whatsapp_inbox["inbox"]})
conversation = link && Conversation.find_by(contact_inbox_id: link.id)
replies = conversation ? conversation.messages.outgoing.where(private: false).to_a : []
settled = Sidekiq::Queue.all.sum(&:size).zero? && Sidekiq::Workers.new.size.zero? &&
          Sidekiq::RetrySet.new.size.zero? &&
          Sidekiq::ScheduledSet.new.all? {{ |job| job.display_class == 'SidekiqAlive::Worker' }}
puts((replies.empty? || !settled) ? 'null' : {{
  statuses: replies.map(&:status).uniq, meta_ids: replies.map(&:source_id).compact,
  errors: replies.map(&:external_error).compact
}}.to_json)
"""
            ),
            timeout=120,
            every=2,
        )
        assert facts["statuses"] == ["sent"]
        assert facts["meta_ids"] == []
        assert facts["errors"] == []
    finally:
        rails(
            f"ContactInbox.where(source_id: '{sender}').each {{ |link| "
            "Conversation.where(contact_inbox_id: link.id).destroy_all }; "
            f"Contact.where(phone_number: '+{sender}').destroy_all"
        )


def test_a_wrongly_signed_whatsapp_webhook_is_refused_and_opens_no_conversation(
    bundle: dict[str, str], whatsapp_inbox: dict[str, Any]
) -> None:
    sender = smoke.FICTIONAL_NUMBER + f"{secrets.randbelow(100):02d}"
    name = smoke.CHECK_SENDER_PREFIX + secrets.token_hex(8)
    inbox = smoke.Inbox(
        whatsapp_inbox["inbox"],
        "E2E WhatsApp",
        "WhatsApp",
        whatsapp_inbox["phone_number_id"],
        phone_number=WHATSAPP_NUMBER,
    )
    path, body = smoke.whatsapp_webhook(inbox, sender, name, "Hello?")
    response = httpx.post(
        f"{bundle['CHAT_ORIGIN']}{path}",
        content=body,
        headers={**smoke.signed("not-the-secret", body), "Content-Type": "application/json"},
        timeout=20,
    )
    assert response.status_code == 401
    kept = ruby_json(
        f"puts({{ contacts: Contact.where(name: '{name}').count,"
        f" links: ContactInbox.where(source_id: '{sender}').count }}.to_json)"
    )
    assert kept == {"contacts": 0, "links": 0}


@pytest.fixture
def daily_cap_reached(bundle: dict[str, str]) -> Iterator[None]:
    """The shop's daily send cap lowered to one, and that one sent today.

    A first visitor's question takes the day's one send, or is held when an
    earlier test already took it.
    """
    refill_message_limit(bundle)
    delivery = settings_table("delivery")
    save_settings_table("delivery", delivery | {"daily_send_cap": 1}, "daily send cap")
    try:
        first = Visitor(bundle["CHAT_ORIGIN"], bundle["CHATWOOT_WEBSITE_TOKEN"])
        first.say("What are your opening hours?")
        until(lambda: audit_for(first.conversation_id or 0), timeout=120)
        yield
    finally:
        save_settings_table("delivery", delivery, "daily send cap")


@pytest.mark.parametrize(
    ("named_by", "outcome"),
    [
        ("the service", ("answered", "sent", "")),
        ("the visitor", ("answer_held", "held", "daily cap reached")),
    ],
)
def test_past_the_daily_cap_only_a_check_the_service_named_is_answered(
    bundle: dict[str, str], daily_cap_reached: None, named_by: str, outcome: tuple[str, str, str]
) -> None:
    # The smoke test asks the running service for each check's name; anyone
    # can type the prefix as their name in the widget.
    name = (
        smoke.check_name(project(), str(LOCAL / "bundle.env"))
        if named_by == "the service"
        else smoke.CHECK_SENDER_PREFIX + secrets.token_hex(8)
    )
    person = Visitor(bundle["CHAT_ORIGIN"], bundle["CHATWOOT_WEBSITE_TOKEN"], name=name)
    try:
        person.say("What are your opening hours?")
        (record,) = until(lambda: audit_for(person.conversation_id or 0), timeout=120)
        assert (record["decision"], record["delivery"], record["held_because"]) == outcome
    finally:
        rails(
            f"Contact.where(name: '{name}').each {{ |contact| "
            "Conversation.where(contact_id: contact.id).destroy_all; contact.destroy! }"
        )
