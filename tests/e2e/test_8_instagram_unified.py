"""Instagram through Meta's Unified Login, against the real local stack.

A Meta app made since Instagram Login closed to new apps offers only "API setup
with Unified login" (Facebook Login for Business): a configuration ID, and the
Meta app's own ID and secret. Chatwoot v4.20.0 and later connect an Instagram
account that way. These tests seed it as an owner would, then walk Chatwoot's
own sign-in (the "Continue" address, Meta's return to ``/instagram/callback``,
the account picker, the webhook subscription) with Meta replaced by
``meta_standin.rb``, and check that the bot answers through
``graph.facebook.com``, that Meta's echo of the bot's own reply (whose id comes
back in another encoding) does not read as a person replying, and that a reply
typed in the Instagram app still does.

What only the live test in docs/instagram.md can show: Meta's real consent
screens and ids, and that Meta delivers messages from people with no role on
the app.
"""

from __future__ import annotations

import base64
import re
import secrets
import subprocess
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from tests.e2e.stack import CHATWOOT, DEPLOY, PROJECT, audit_for, compose, rails, stack, until
from tests.e2e.test_7_instagram import (
    Instagram,
    body,
    deliver,
    ruby_json,
    sends,
    sent,
    with_meta,
)

MODE = "auto"
pytestmark = pytest.mark.usefixtures("mode")

META_APP_ID = "987654321012345"
META_APP_SECRET = "example-meta-app-secret-" + "1" * 8
META_VERIFY_TOKEN = "example-messenger-verify-token"
CONFIGURATION_ID = "2538373900000000"
# What the owner has once Messenger is set up, plus the configuration ID.
SETTINGS = {
    "FB_APP_ID": META_APP_ID,
    "FB_APP_SECRET": META_APP_SECRET,
    "FB_VERIFY_TOKEN": META_VERIFY_TOKEN,
    "FACEBOOK_API_VERSION": "v24.0",
    "INSTAGRAM_CONFIGURATION_ID": CONFIGURATION_ID,
}
WRITTEN = (
    "INSTAGRAM_LOGIN_METHOD",
    "INSTAGRAM_UNIFIED_APP_ID",
    "INSTAGRAM_CONFIGURATION_ID",
    "INSTAGRAM_VERIFY_TOKEN",
    "ENABLE_INSTAGRAM_CHANNEL_HUMAN_AGENT",
)


def loaded() -> dict[str, Any]:
    """Instagram's settings as Chatwoot reads them, and which app secret it has."""
    names = " ".join(WRITTEN)
    found = ruby_json(
        f"puts %w[{names}].to_h {{ |k| [k, GlobalConfigService.load(k, nil)] }}"
        ".merge('secret' => GlobalConfigService.load('INSTAGRAM_UNIFIED_APP_SECRET', nil)).to_json"
    )
    assert isinstance(found, dict)
    return found


def clear() -> None:
    """Leave the stack as up left it: no Messenger or Instagram settings."""
    rails(
        "InstallationConfig.where(name: %w[FB_APP_ID FB_APP_SECRET FB_VERIFY_TOKEN "
        "INSTAGRAM_UNIFIED_APP_ID INSTAGRAM_UNIFIED_APP_SECRET INSTAGRAM_CONFIGURATION_ID "
        "INSTAGRAM_VERIFY_TOKEN]).find_each { |c| c.update!(value: '') }; "
        "InstallationConfig.find_by(name: 'INSTAGRAM_LOGIN_METHOD')"
        "&.update!(value: 'instagram_login'); "
        "GlobalConfig.clear_cache"
    )


def refused(env: dict[str, str]) -> str:
    """The seed's reason for refusing ``env``; fails if it does not refuse."""
    with pytest.raises(subprocess.CalledProcessError) as caught:
        stack("seed", env=env)
    return str(caught.value.stderr)


@pytest.fixture(scope="module")
def seeded() -> Iterator[None]:
    stack("seed", env=SETTINGS)
    yield
    clear()


def test_the_seed_defaults_to_the_meta_apps_id_secret_and_verify_token(seeded: None) -> None:
    assert loaded() == {
        "INSTAGRAM_LOGIN_METHOD": "unified_login",
        "INSTAGRAM_UNIFIED_APP_ID": META_APP_ID,
        "INSTAGRAM_CONFIGURATION_ID": CONFIGURATION_ID,
        "INSTAGRAM_VERIFY_TOKEN": META_VERIFY_TOKEN,
        "ENABLE_INSTAGRAM_CHANNEL_HUMAN_AGENT": False,
        "secret": META_APP_SECRET,
    }


def test_instagrams_own_verify_token_and_another_apps_credentials_win(seeded: None) -> None:
    try:
        stack(
            "seed",
            env={
                **SETTINGS,
                "INSTAGRAM_VERIFY_TOKEN": "example-instagram-verify-token",
                "INSTAGRAM_UNIFIED_APP_ID": "111222333444555",
                "INSTAGRAM_UNIFIED_APP_SECRET": "example-other-app-secret",
                # Left from Instagram Login's instructions: unused with a configuration ID.
                "INSTAGRAM_APP_ID": "placeholder",
            },
        )
        found = loaded()
        assert found["INSTAGRAM_VERIFY_TOKEN"] == "example-instagram-verify-token"
        assert found["INSTAGRAM_UNIFIED_APP_ID"] == "111222333444555"
        assert found["secret"] == "example-other-app-secret"
        assert found["INSTAGRAM_LOGIN_METHOD"] == "unified_login"
    finally:
        stack("seed", env=SETTINGS)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (
            {"INSTAGRAM_CONFIGURATION_ID": "Instagram API (Unified Login)"},
            "configuration ID, digits only",
        ),
        ({"FB_APP_ID": ""}, "needs the Meta app ID"),
        ({"FB_APP_ID": "", "INSTAGRAM_UNIFIED_APP_ID": "my-app"}, "needs the Meta app ID"),
        (
            {"FB_APP_ID": "", "FB_APP_SECRET": "", "INSTAGRAM_UNIFIED_APP_ID": META_APP_ID},
            "needs the Meta app secret",
        ),
        (
            {
                "FB_APP_ID": "",
                "FB_VERIFY_TOKEN": "",
                "INSTAGRAM_UNIFIED_APP_ID": META_APP_ID,
                "INSTAGRAM_UNIFIED_APP_SECRET": META_APP_SECRET,
            },
            "needs a webhook verify token",
        ),
    ],
)
def test_the_seed_refuses_what_unified_login_cannot_use_and_changes_nothing(
    seeded: None, change: dict[str, str], reason: str
) -> None:
    before = loaded()
    assert reason in refused({**SETTINGS, **change})
    assert loaded() == before


def test_the_seed_refuses_without_chatwoots_encryption_keys_and_changes_nothing(
    seeded: None,
) -> None:
    # The seed as stack.sh runs it, in a rails process whose encryption keys
    # are empty; it stops at its checks, before the names below are used.
    before = loaded()
    names = {
        "CHATWOOT_ADMIN_EMAIL": "unused@example.com",
        "CHATWOOT_ADMIN_PASSWORD": "unused",
        "TEST_FIXTURES": "false",
        "BOT_OUTGOING_URL": "http://unused.example",
        "DASHBOARD_APP_URL": "http://unused.example",
        "WIDGET_ORIGIN": "http://unused.example",
        "FALLBACK_TEXT": "unused",
        "ACTIVE_RECORD_ENCRYPTION_PRIMARY_KEY": "",
        **SETTINGS,
    }
    command = [
        "docker",
        "compose",
        "-p",
        PROJECT,
        "-f",
        str(DEPLOY / "compose.yaml"),
        "exec",
        "-T",
        *[arg for name, value in names.items() for arg in ("-e", f"{name}={value}")],
        "rails",
        "bundle",
        "exec",
        "rails",
        "runner",
        "-",
    ]
    done = subprocess.run(  # noqa: S603 - the stack's own project and seed
        command,
        input="".join(
            (DEPLOY / name).read_text()
            for name in ("seed_common.rb", "seed_installation.rb", "seed_account.rb")
        ),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert done.returncode != 0
    assert "needs Chatwoot's Active Record encryption keys" in done.stderr
    assert loaded() == before


# ---- connecting an account, and answering it ---------------------------------


def authorize(tokens: dict[str, str]) -> httpx.URL:
    """Where the dashboard's Add Inbox > Instagram > Continue sends the owner."""
    response = httpx.post(
        f"{CHATWOOT}/api/v1/accounts/{tokens['CHATWOOT_ACCOUNT_ID']}/instagram/authorization",
        headers={"api_access_token": tokens["CHATWOOT_ADMIN_TOKEN"]},
        timeout=20,
    )
    assert response.status_code == 200, response.text
    return httpx.URL(response.json()["url"])


def test_continue_opens_facebook_login_for_business_with_the_configuration(
    seeded: None, tokens: dict[str, str]
) -> None:
    url = authorize(tokens)
    assert (url.host, url.path) == ("www.facebook.com", "/dialog/oauth")
    assert url.params["client_id"] == META_APP_ID
    assert url.params["config_id"] == CONFIGURATION_ID
    assert url.params["redirect_uri"] == f"{CHATWOOT}/instagram/callback"
    assert url.params["response_type"] == "code"
    assert url.params["state"]


def test_metas_webhook_check_and_events_use_the_meta_apps_token_and_secret(seeded: None) -> None:
    def check(token: str) -> httpx.Response:
        return httpx.get(
            f"{CHATWOOT}/webhooks/instagram",
            params={
                "hub.mode": "subscribe",
                "hub.challenge": "1158201444",
                "hub.verify_token": token,
            },
            timeout=20,
        )

    accepted = check(META_VERIFY_TOKEN)
    assert (accepted.status_code, accepted.text) == (200, "1158201444")
    assert check("another-token").status_code == 401
    # An account Chatwoot does not have, so the queued job finds nothing to do.
    raw = body("question", IG_ACCOUNT_ID="999000999", VISITOR_ID="999000998", MID="m-x", TEXT="hi")
    assert deliver(raw, secret=META_APP_SECRET).status_code == 200
    assert deliver(raw, secret="another-secret").status_code == 401


def echo_id(sent_id: str) -> str:
    """The id Meta's echo carries for a message its send API called ``sent_id``.

    The send API answers new_ig_dm_item:...; the echo says ig_dm_item:... for
    the same account, thread and message, in the same escaped base64.
    """
    escapes = {"A": "Z", "B": "/", "C": "+", "D": "="}
    raw = base64.b64decode(re.sub("Z([ABCD])", lambda m: escapes[m[1]], sent_id)).decode()
    assert raw.startswith("new_ig_dm_item:1:IGMessageID:"), raw
    encoded = base64.b64encode(raw.replace("new_ig_dm_item", "ig_dm_item", 1).encode()).decode()
    return re.sub("[Z/+=]", lambda m: "Z" + {"Z": "A", "/": "B", "+": "C", "=": "D"}[m[0]], encoded)


class Unified(Instagram):
    """An account connected through Unified Login: Meta signs with the Meta app secret."""

    def says(self, visitor: str, fixture: str = "question", text: str = "") -> str:
        mid = f"aWdfZAG1f{secrets.token_hex(12)}"
        raw = body(
            fixture,
            IG_ACCOUNT_ID=self.account_id,
            VISITOR_ID=visitor,
            MID=mid,
            TEXT=text or "What are your opening hours?",
        )
        response = deliver(raw, secret=META_APP_SECRET)
        assert response.status_code == 200, response.text
        return mid

    def echo(self, visitor: str, mid: str, text: str) -> None:
        raw = body("echo", IG_ACCOUNT_ID=self.account_id, VISITOR_ID=visitor, MID=mid, TEXT=text)
        response = deliver(raw, secret=META_APP_SECRET)
        assert response.status_code == 200, response.text


@pytest.fixture(scope="module")
def connected(seeded: None, tokens: dict[str, str]) -> Iterator[Unified]:
    """An account connected the way the owner connects it, with Sidekiq stopped."""
    account_id = str(17_841_400_000_000_000 + secrets.randbelow(10**12))
    state = authorize(tokens).params["state"]
    account = tokens["CHATWOOT_ACCOUNT_ID"]
    compose("stop", "sidekiq")
    try:
        # Meta sends the owner back to the callback with a code; Chatwoot
        # exchanges it, lists the shared accounts and shows its picker, whose
        # choice it posts to connections. Run through Rails' own routing.
        made = with_meta(
            f"""
MetaStandIn::ASSIGNED << {{ 'id' => {account_id!r}, 'username' => 'vietnamhearts.example' }}
s = ActionDispatch::Integration::Session.new(Rails.application)
s.host! {CHATWOOT.removeprefix("http://")!r}
s.get '/instagram/callback', params: {{ code: 'standin-code', state: {state!r} }}
picker = s.response.location
token = Rack::Utils.parse_query(URI(picker).query)['connection_token']
s.post '/api/v1/accounts/{account}/instagram/connections',
       params: {{ connection_token: token, instagram_id: {account_id!r} }}.to_json,
       headers: {{ 'api_access_token' => {tokens["CHATWOOT_ADMIN_TOKEN"]!r},
                  'Content-Type' => 'application/json' }}
channel = Channel::Instagram.find_by(instagram_id: {account_id!r})
MetaStandIn.report(picker: picker, status: s.response.status, inbox: channel&.inbox&.id,
                   auth_type: channel&.auth_type, configuration: channel&.configuration_id,
                   expires_at: channel&.expires_at,
                   encrypted: channel && channel.encrypted_attribute?(:access_token))
"""
        )
        assert made["errors"] == [], made["errors"]
        assert (
            f"/app/accounts/{account}/settings/inboxes/new/instagram?connection_token="
            in made["picker"]
        )
        assert made["status"] == 200, made
        assert (made["auth_type"], made["configuration"]) == ("unified_login", CONFIGURATION_ID)
        assert made["expires_at"] is None
        assert made["encrypted"] is True
        assert [(c["method"], c["host"], c["path"]) for c in made["calls"]] == [
            ("GET", "graph.facebook.com", "/v22.0/oauth/access_token"),
            ("GET", "graph.facebook.com", "/v22.0/me/assigned_instagram_accounts"),
            ("POST", "graph.facebook.com", f"/v22.0/{account_id}/subscribed_apps"),
        ]
        assert (
            made["calls"][2]["query"]["subscribed_fields"]
            == "messages,message_reactions,messaging_seen"
        )
        # The owner runs the seed again to put the bot on the new inbox.
        stack("seed", env=SETTINGS)
        yield Unified(account_id, int(made["inbox"]), tokens["CHATWOOT_ADMIN_TOKEN"])
        with_meta(f"Inbox.find({made['inbox']}).destroy!; MetaStandIn.report")
    finally:
        compose("start", "sidekiq")


def test_the_seed_attaches_the_bot_to_the_connected_inbox(connected: Unified) -> None:
    attached = ruby_json(
        f"puts AgentBotInbox.where(inbox_id: {connected.inbox})"
        ".map { |a| a.agent_bot.name }.to_json"
    )
    assert attached == ["Library assistant"]


def test_answered_through_graph_facebook_and_its_own_echo_does_not_silence_it(
    connected: Unified,
) -> None:
    visitor = connected.visitor()
    connected.says(visitor)
    report = connected.run(sent(visitor, 1), profiles=(visitor,))
    (reply,) = sends(report)
    assert (reply["host"], reply["path"]) == (
        "graph.facebook.com",
        f"/v22.0/{connected.account_id}/messages",
    )
    assert reply["body"]["recipient"] == {"id": visitor}
    # Meta's echo of that reply, with the id in its other encoding.
    connected.echo(
        visitor, echo_id(reply["response"]["message_id"]), reply["body"]["message"]["text"]
    )
    connected.says(visitor, text="And on Sundays?")
    report = connected.run(sent(visitor, 2))
    found = connected.conversation(report, visitor)
    assert not any(m["echo"] for m in found["messages"]), found["messages"]
    assert len(sends(report)) == 1  # the second answer
    conversation = found["id"]
    assert not [r for r in audit_for(conversation) if r["decision"] == "person_replied"]


def test_a_reply_typed_in_the_instagram_app_hands_the_conversation_to_the_person(
    connected: Unified,
) -> None:
    visitor = connected.visitor()
    connected.says(visitor)
    report = connected.run(sent(visitor, 1), profiles=(visitor,))
    conversation = connected.conversation(report, visitor)["id"]
    typed = "We will call you tomorrow"
    connected.echo(visitor, f"aWdfZAG1f{secrets.token_hex(12)}", typed)
    report = connected.run(f"Message.where(inbox: inbox, content: {typed!r}).exists?")
    (echo,) = [m for m in connected.conversation(report, visitor)["messages"] if m["echo"]]
    assert (echo["type"], echo["sender"]) == ("outgoing", None)
    until(lambda: [r for r in audit_for(conversation) if r["decision"] == "person_replied"] or None)
    connected.says(visitor, text="Thanks, and what time?")
    report = connected.run("true")
    assert not sends(report)
    until(
        lambda: [r for r in audit_for(conversation) if r["decision"] == "left_for_person"] or None
    )
