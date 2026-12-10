"""Instagram direct messages against the real local stack, with a stand-in for Meta.

Meta's side is the only part replaced. Each test sends Chatwoot v4.19.1's own
``/webhooks/instagram`` endpoint a signed webhook body in Meta's format
(``tests/e2e/fixtures/instagram``), exactly as Meta would. Chatwoot checks the
signature and queues its Instagram job; with the stack's Sidekiq stopped,
``meta_standin.rb`` runs Chatwoot's queued jobs in a ``rails runner`` process
where every call to Meta's hosts gets a recorded answer and is remembered,
and any other connection to Meta is refused. So Chatwoot fetches the visitor's
profile, records the message, tells the inbox-core service, and sends the
service's reply to Instagram's send API, all with Chatwoot's and inbox-core's
real code; the tests read what reached "Meta" and what Chatwoot recorded.

What only the live test in docs/instagram.md can show: that Meta delivers
messages from people with no role on the app, the real payloads, the real
token exchange and that Meta accepts the replies.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import subprocess
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest

from inbox_core.chatwoot.meta import INSTAGRAM_BYTES
from tests.e2e.stack import CHATWOOT, audit_for, compose, rails, stack, tab, until

MODE = "draft"
pytestmark = pytest.mark.usefixtures("mode")

HERE = Path(__file__).parent
FIXTURES = HERE / "fixtures" / "instagram"
STANDIN = (HERE / "meta_standin.rb").read_text()
APP_ID = "1234567890"
APP_SECRET = "example-instagram-secret-" + "0" * 8
VERIFY_TOKEN = "example-instagram-verify-token"
SETTINGS = {
    "INSTAGRAM_APP_ID": APP_ID,
    "INSTAGRAM_APP_SECRET": APP_SECRET,
    "INSTAGRAM_VERIFY_TOKEN": VERIFY_TOKEN,
}
QUESTION = "What are your opening hours?"
HOLDING = "A volunteer will read your message"
# Vietnamese, as many Vietnam Hearts visitors write: about 1,500 bytes of
# UTF-8 in 1,100 characters, so one Instagram message cannot hold it.
LONG_REPLY = "\n\n".join(
    [
        "Chào bạn! Cảm ơn bạn đã nhắn tin cho chúng tôi. "
        "Thư viện dụng cụ mở cửa từ thứ Ba đến thứ Sáu, từ tám giờ sáng đến sáu giờ chiều, "
        "và thứ Bảy từ chín giờ sáng đến bốn giờ chiều."
    ]
    * 6
)


def ruby_json(script: str) -> Any:
    """The last line ``script`` prints, read as JSON (Chatwoot logs before it)."""
    return json.loads(rails(script).strip().splitlines()[-1])


def with_meta(script: str) -> Any:
    """Run ``script`` in Chatwoot with the stand-in for Meta loaded; its JSON report."""
    try:
        return ruby_json(STANDIN + "\n" + script)
    except subprocess.CalledProcessError as exc:
        # Ruby's own message, not the whole script echoed back.
        raise AssertionError(str(exc.stderr).strip().splitlines()[:3]) from None


def body(name: str, **values: str) -> bytes:
    """A fixture with its placeholders filled in."""
    text = (FIXTURES / f"{name}.json").read_text()
    for key, value in values.items():
        text = text.replace(f"<{key}>", json.dumps(value)[1:-1])
    assert "<" not in text, f"unfilled placeholder in {name}.json"
    return text.encode()


def deliver(raw: bytes, secret: str = APP_SECRET) -> httpx.Response:
    """POST ``raw`` to Chatwoot's Instagram webhook, signed as Meta signs it."""
    signature = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return httpx.post(
        f"{CHATWOOT}/webhooks/instagram",
        content=raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": f"sha256={signature}"},
        timeout=20,
    )


@pytest.fixture(scope="module")
def seeded() -> Iterator[None]:
    stack("seed", env=SETTINGS)
    yield
    # Leave the stack as up left it: no Instagram settings.
    rails(
        "InstallationConfig.where(name: %w[INSTAGRAM_APP_ID INSTAGRAM_APP_SECRET "
        "INSTAGRAM_VERIFY_TOKEN]).find_each { |c| c.update!(value: '') }; GlobalConfig.clear_cache"
    )


def test_the_seed_puts_the_settings_where_chatwoot_reads_them(seeded: None) -> None:
    loaded = ruby_json(
        "puts %w[INSTAGRAM_APP_ID INSTAGRAM_VERIFY_TOKEN INSTAGRAM_API_VERSION "
        "ENABLE_INSTAGRAM_CHANNEL_HUMAN_AGENT].to_h { |k| [k, GlobalConfigService.load(k, nil)] }"
        ".merge('secret' => GlobalConfigService.load('INSTAGRAM_APP_SECRET', '') == "
        f"'{APP_SECRET}').to_json"
    )
    assert loaded == {
        "INSTAGRAM_APP_ID": APP_ID,
        "INSTAGRAM_VERIFY_TOKEN": VERIFY_TOKEN,
        "INSTAGRAM_API_VERSION": "v22.0",
        "ENABLE_INSTAGRAM_CHANNEL_HUMAN_AGENT": False,
        "secret": True,
    }


def test_the_seed_refuses_an_app_id_that_is_not_digits(seeded: None) -> None:
    with pytest.raises(Exception, match="returned non-zero"):
        stack("seed", env={**SETTINGS, "INSTAGRAM_APP_ID": "my-app"})
    with pytest.raises(Exception, match="returned non-zero"):
        stack("seed", env={**SETTINGS, "INSTAGRAM_APP_SECRET": ""})
    stack("seed", env=SETTINGS)


def test_continue_with_instagram_asks_for_the_seeded_app(
    seeded: None, tokens: dict[str, str]
) -> None:
    # What the dashboard's "Continue with Instagram" button opens. Chatwoot
    # builds the address itself; nothing is sent to Meta.
    response = httpx.post(
        f"{CHATWOOT}/api/v1/accounts/{tokens['CHATWOOT_ACCOUNT_ID']}/instagram/authorization",
        headers={"api_access_token": tokens["CHATWOOT_ADMIN_TOKEN"]},
        timeout=20,
    )
    assert response.status_code == 200, response.text
    url = httpx.URL(response.json()["url"])
    assert (url.host, url.path) == ("www.instagram.com", "/oauth/authorize")
    assert url.params["client_id"] == APP_ID
    assert url.params["redirect_uri"] == f"{CHATWOOT}/instagram/callback"
    assert url.params["scope"] == "instagram_business_basic,instagram_business_manage_messages"


def test_metas_webhook_check_gets_the_challenge_back_only_with_the_verify_token(
    seeded: None,
) -> None:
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

    accepted = check(VERIFY_TOKEN)
    assert (accepted.status_code, accepted.text) == (200, "1158201444")
    assert check("another-token").status_code == 401


def test_events_are_accepted_only_when_signed_with_the_seeded_secret(seeded: None) -> None:
    # An account Chatwoot does not have, so the queued job finds nothing to do.
    raw = body(
        "question", IG_ACCOUNT_ID="999000999", VISITOR_ID="999000998", MID="m-unknown", TEXT="hi"
    )
    assert deliver(raw).status_code == 200
    assert deliver(raw, secret="another-secret").status_code == 401
    unsigned = httpx.post(
        f"{CHATWOOT}/webhooks/instagram",
        content=raw,
        headers={"Content-Type": "application/json"},
        timeout=20,
    )
    assert unsigned.status_code == 401


# ---- the whole path, with Sidekiq's jobs run beside the stand-in -------------


class Instagram:
    """One connected Instagram account: its inbox and a fresh id per visitor."""

    def __init__(self, account_id: str, inbox: int, admin_token: str) -> None:
        self.account_id = account_id
        self.inbox = inbox
        self.admin_token = admin_token

    def visitor(self) -> str:
        return str(1_100_000_000_000_000 + secrets.randbelow(10**15))

    def says(self, visitor: str, fixture: str = "question", text: str = QUESTION) -> str:
        """The visitor sends a direct message; Meta posts it to Chatwoot. Its message id."""
        mid = f"aWdfZAG1f{secrets.token_hex(12)}"
        values = {"IG_ACCOUNT_ID": self.account_id, "VISITOR_ID": visitor, "MID": mid}
        if fixture in ("question", "echo"):
            values["TEXT"] = text
        response = deliver(body(fixture, **values))
        assert response.status_code == 200, response.text
        return mid

    def echo(self, visitor: str, mid: str, text: str) -> None:
        """Meta's echo of a message the account sent to ``visitor``."""
        raw = body("echo", IG_ACCOUNT_ID=self.account_id, VISITOR_ID=visitor, MID=mid, TEXT=text)
        response = deliver(raw)
        assert response.status_code == 200, response.text

    def run(
        self,
        until_ruby: str,
        *,
        profiles: tuple[str, ...] = (),
        setup: str = "",
        ready: str = "/tmp/meta-standin-ready",  # noqa: S108 - inside the rails container
    ) -> Any:
        """Run Chatwoot's jobs beside the stand-in until ``until_ruby`` is true.

        Reports what reached Meta, any job errors, and this inbox's
        conversations as Chatwoot recorded them. The file ``ready``, in the
        rails container, exists while the jobs are being run.
        """
        # One line of JSON, which Python's repr makes a Ruby string literal.
        profile = json.dumps(json.loads((FIXTURES / "profile.json").read_text()))
        script = "".join(
            f"MetaStandIn::PROFILES[{visitor!r}] = "
            f"JSON.parse({profile.replace('<VISITOR_ID>', visitor)!r})\n"
            for visitor in profiles
        )
        report = with_meta(
            script
            + setup
            + f"""
inbox = Inbox.find({self.inbox})
of = ->(source) {{ inbox.conversations.joins(:contact_inbox)
                   .find_by(contact_inboxes: {{ source_id: source }}) }}
File.write({ready!r}, '')
done = MetaStandIn.drain(seconds: 90) {{ {until_ruby} }}
File.delete({ready!r})
conversations = inbox.conversations.order(:id).map do |c|
  {{ id: c.display_id, status: c.status, labels: c.label_list, assignee: c.assignee_id,
     contact: c.contact.name, source: c.contact_inbox.source_id,
     username: c.contact.additional_attributes['social_instagram_user_name'],
     messages: c.messages.order(:id).map {{ |m|
       {{ type: m.message_type, private: m.private, sender: m.sender_type, content: m.content,
          source_id: m.source_id, echo: m.content_attributes['external_echo'] == true,
          files: m.attachments.map(&:file_type) }} }} }}
end
MetaStandIn.report(done: done, conversations: conversations)
"""
        )
        assert report["errors"] == [], report["errors"]
        assert report["done"], "timed out waiting for Chatwoot's jobs"
        return report

    def run_while[T](self, action: Callable[[], T], until_ruby: str) -> tuple[T, Any]:
        """Start running Chatwoot's jobs, then do ``action`` while they run.

        For an action that waits on a job, such as a reply in parts: the
        service posts the next part only once Chatwoot has sent the last.
        """
        ready = f"/tmp/meta-standin-{secrets.token_hex(4)}"  # noqa: S108 - in the container
        with ThreadPoolExecutor(1) as pool:
            running = pool.submit(self.run, until_ruby, ready=ready)

            def started() -> bool:
                if running.done():
                    running.result()  # raises what went wrong
                try:
                    compose("exec", "-T", "rails", "test", "-f", ready)
                except subprocess.CalledProcessError:
                    return False
                return True

            until(started, timeout=120, every=1)
            done = action()
            return done, running.result()

    def conversation(self, report: dict[str, Any], visitor: str) -> dict[str, Any]:
        (found,) = [c for c in report["conversations"] if c["source"] == visitor]
        assert isinstance(found, dict)
        return found


def held(visitor: str) -> str:
    """Ruby: the visitor's conversation has a draft waiting in the tab."""
    return f"of.({visitor!r})&.label_list.to_a.include?('draft-pending')"


def handed_off(visitor: str) -> str:
    """Ruby: the visitor's conversation was handed to a person."""
    return f"of.({visitor!r})&.then {{ |c| c.open? && c.label_list.include?('handoff') }}"


def sent(visitor: str, count: int) -> str:
    """Ruby: ``count`` replies in the visitor's conversation have Meta's message id."""
    return (
        f"of.({visitor!r}).messages.outgoing.where(private: false)"
        f".where.not(source_id: nil).count >= {count}"
    )


def sends(report: dict[str, Any]) -> list[dict[str, Any]]:
    """What Chatwoot posted to Instagram's send API."""
    return [c for c in report["calls"] if c["method"] == "POST" and c["path"].endswith("/messages")]


@pytest.fixture(scope="module")
def instagram(seeded: None, tokens: dict[str, str]) -> Iterator[Instagram]:
    """A connected Instagram account answered by the bot, with Sidekiq stopped."""
    account_id = str(17_841_400_000_000_000 + secrets.randbelow(10**12))
    compose("stop", "sidekiq")
    try:
        made = with_meta(
            f"""
account = Account.find({int(tokens["CHATWOOT_ACCOUNT_ID"])})
channel = Channel::Instagram.create!(account: account, instagram_id: '{account_id}',
                                     access_token: 'standin-token', expires_at: 60.days.from_now)
inbox = account.inboxes.create!(account: account, channel: channel, name: 'example.account')
MetaStandIn.report(inbox: inbox.id)
"""
        )
        # Chatwoot subscribed the account to its webhooks, through the stand-in.
        assert [(c["method"], c["path"]) for c in made["calls"]] == [
            ("POST", f"/v22.0/{account_id}/subscribed_apps")
        ]
        stack("seed", env=SETTINGS)
        yield Instagram(
            account_id,
            int(made["inbox"]),
            tokens["CHATWOOT_ADMIN_TOKEN"],
        )
        with_meta(f"Inbox.find({made['inbox']}).destroy!; MetaStandIn.report")
    finally:
        compose("start", "sidekiq")


@pytest.fixture(scope="module")
def session(instagram: Instagram) -> str:
    # The administrator is a member of every Instagram inbox (the seed's hand-off setting).
    response = tab("POST", "/tab/session", body={"chatwoot_token": instagram.admin_token})
    assert response.status_code == 200, response.text
    found: str = response.json()["session_token"]
    return found


def drafts(session: str, conversation: int) -> list[dict[str, Any]]:
    response = tab("GET", f"/tab/conversations/{conversation}/drafts", session=session)
    assert response.status_code == 200, response.text
    found: list[dict[str, Any]] = response.json()["drafts"]
    return found


def send(session: str, conversation: int, draft: dict[str, Any], text: str) -> httpx.Response:
    return tab(
        "POST",
        f"/tab/conversations/{conversation}/drafts/{draft['id']}/send",
        session=session,
        body={"action_token": draft["action_token"], "text": text},
    )


def test_the_seed_attaches_the_bot_and_the_person_on_call(instagram: Instagram) -> None:
    inbox = instagram.inbox
    attached = ruby_json(
        f"puts({{ bots: AgentBotInbox.where(inbox_id: {inbox}).map {{ |a| a.agent_bot.name }}, "
        f"members: InboxMember.where(inbox_id: {inbox}).map {{ |m| m.user.email }} }}.to_json)"
    )
    assert attached == {"bots": ["Library assistant"], "members": ["admin@brambleford.example"]}


def test_a_question_reaches_the_tab_and_the_approved_answer_reaches_instagram_in_parts(
    instagram: Instagram, session: str
) -> None:
    visitor = instagram.visitor()
    asked = instagram.says(visitor)
    report = instagram.run(held(visitor), profiles=(visitor,))
    # Chatwoot asked Meta who wrote, and recorded the question under that name.
    assert any(c["method"] == "GET" and c["path"].endswith(f"/{visitor}") for c in report["calls"])
    found = instagram.conversation(report, visitor)
    assert (found["contact"], found["username"]) == ("Example Visitor", "example.visitor")
    (question,) = found["messages"][:1]
    assert (question["type"], question["content"], question["source_id"]) == (
        "incoming",
        QUESTION,
        asked,
    )
    assert sends(report) == [], "draft mode: nothing reaches the visitor yet"

    (draft,) = drafts(session, found["id"])
    response, report = instagram.run_while(
        lambda: send(session, found["id"], draft, LONG_REPLY), sent(visitor, 2)
    )
    assert response.status_code == 200, response.text
    parts = sends(report)
    assert len(parts) == 2
    for part in parts:
        assert part["body"]["recipient"] == {"id": visitor}
        assert len(part["body"]["message"]["text"].encode()) <= INSTAGRAM_BYTES
    assert " ".join(p["body"]["message"]["text"] for p in parts).split() == LONG_REPLY.split()
    # Chatwoot kept Meta's id for each part, which is how it knows their echoes.
    found = instagram.conversation(report, visitor)
    outgoing = [m for m in found["messages"] if m["type"] == "outgoing" and not m["private"]]
    assert [m["source_id"] for m in outgoing] == [p["response"]["message_id"] for p in parts]

    # Meta echoes each part back. Chatwoot knows them, so the bot is not
    # silenced as if a person had replied: the next question is drafted.
    for message in outgoing:
        instagram.echo(visitor, message["source_id"], "x")
    instagram.says(visitor)
    report = instagram.run(held(visitor))
    found = instagram.conversation(report, visitor)
    assert not any(m["echo"] for m in found["messages"])
    until(lambda: [r for r in audit_for(found["id"]) if r["decision"] == "answer_held"][1:] or None)


def test_a_reply_typed_in_the_instagram_app_silences_the_bot(instagram: Instagram) -> None:
    visitor = instagram.visitor()
    instagram.says(visitor)
    report = instagram.run(held(visitor), profiles=(visitor,))
    conversation = instagram.conversation(report, visitor)["id"]
    instagram.echo(visitor, f"aWdfZAG1f{secrets.token_hex(12)}", "We will call you tomorrow")
    report = instagram.run(
        "Message.where(inbox: inbox, content: 'We will call you tomorrow').exists?"
    )
    (typed,) = [m for m in instagram.conversation(report, visitor)["messages"] if m["echo"]]
    assert (typed["type"], typed["sender"]) == ("outgoing", None)
    until(lambda: [r for r in audit_for(conversation) if r["decision"] == "person_replied"] or None)
    instagram.says(visitor)
    instagram.run("true")
    until(
        lambda: [r for r in audit_for(conversation) if r["decision"] == "left_for_person"] or None
    )


def test_a_photo_with_no_text_goes_to_a_person_with_the_holding_message(
    instagram: Instagram,
) -> None:
    visitor = instagram.visitor()
    instagram.says(visitor, "photo")
    report = instagram.run(
        handed_off(visitor),
        profiles=(visitor,),
    )
    found = instagram.conversation(report, visitor)
    assert found["messages"][0]["files"] == ["image"]
    assert any(c["method"] == "DOWNLOAD" for c in report["calls"]), "Chatwoot kept the photo"
    (holding,) = sends(report)
    assert holding["body"]["recipient"] == {"id": visitor}
    assert HOLDING in holding["body"]["message"]["text"]
    assert found["status"] == "open"
    assert "handoff" in found["labels"]


def test_a_story_mention_is_not_read_as_a_question(instagram: Instagram) -> None:
    visitor = instagram.visitor()
    mid = f"aWdfZAG1f{secrets.token_hex(12)}"
    story = json.dumps(
        {
            "story": {
                "mention": {"id": "18000000000000000", "link": "https://lookaside.fbsbx.com/x"}
            },
            "from": {"username": "example.visitor", "id": visitor},
        }
    )
    raw = body("story_mention", IG_ACCOUNT_ID=instagram.account_id, VISITOR_ID=visitor, MID=mid)
    assert deliver(raw).status_code == 200
    report = instagram.run(
        handed_off(visitor),
        profiles=(visitor,),
        setup=f"MetaStandIn::STORIES[{mid!r}] = JSON.parse({story!r})\n",
    )
    found = instagram.conversation(report, visitor)
    # Chatwoot wrote this text itself; the visitor wrote nothing.
    assert found["messages"][0]["content"] == "example.visitor mentioned you in the story: "
    (record,) = until(lambda: audit_for(found["id"]) or None)
    assert (record["decision"], record["reason"]) == ("handed_off", "attachment with no text")
    (holding,) = sends(report)
    assert HOLDING in holding["body"]["message"]["text"]


def test_a_draft_approved_after_24_hours_is_refused_before_anything_is_sent(
    instagram: Instagram, session: str
) -> None:
    visitor = instagram.visitor()
    instagram.says(visitor)
    report = instagram.run(held(visitor), profiles=(visitor,))
    found = instagram.conversation(report, visitor)
    rails(
        f"Conversation.find_by(display_id: {found['id']}, inbox_id: {instagram.inbox})"
        ".messages.incoming.update_all(created_at: 25.hours.ago)"
    )
    (draft,) = drafts(session, found["id"])
    response = send(session, found["id"], draft, draft["text"])
    assert response.status_code == 409
    assert response.json()["error"].startswith(
        "Instagram only accepts a reply within 24 hours of the visitor's last message"
    )
    report = instagram.run("true")
    assert sends(report) == []
    # Draft mode's private note stays; nothing public was recorded as sent.
    assert [
        m
        for m in instagram.conversation(report, visitor)["messages"]
        if m["type"] == "outgoing" and not m["private"]
    ] == []
