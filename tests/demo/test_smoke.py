"""deploy/demo/smoke.py: what the deploy gate accepts on each channel, in each delivery mode.

The records are shaped as the service's audit log writes them
(inbox_core.pipeline.AuditRecord): ``decision`` is ``answered``, ``answer_held``
or ``handed_off``, and ``delivery`` is ``held`` or ``sent``.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import importlib.util
import json
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from inbox_core.chatwoot.__main__ import main as service_main
from inbox_core.chatwoot.check_names import CheckNames
from inbox_core.pipeline import UNAVAILABLE
from inbox_core.store import IDENTITY

ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("smoke", ROOT / "deploy" / "demo" / "smoke.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # As an import would: dataclasses look their module up while it runs.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


smoke = _load()

MODEL = "litellm:litellm_proxy/assistant"
"""The classifier the demo's audit records name when a model route answered."""

HELD = {
    "decision": "answer_held",
    "classifier": MODEL,
    "delivery": "held",
    "sources": ["QCW-hours"],
}
ANSWERED = {"decision": "answered", "classifier": MODEL, "delivery": "sent", "sources": ["QCW-01"]}
# No model route answered (a made-up key, say): the classifier was unavailable,
# and the visitor gets the holding message.
HANDED_OFF = {
    "decision": "handed_off",
    "category": "human_other",
    "tier": "needs_admin",
    "classifier": UNAVAILABLE,
    "delivery": "sent",
    "sources": [],
}
HOLDING = ["Thanks for your message. A person will get back to you soon."]
HOURS = "We are open Tuesday to Friday, 8am to 6pm, and on Saturdays from 9am to 4pm."

SHOP_AUTO = smoke.Expect("What are your opening hours?", ("Tuesday", "Saturday"), "auto")
SHOP_DRAFT = smoke.Expect("What are your opening hours?", ("Tuesday", "Saturday"), "draft")
SHOP_OFF = smoke.Expect("What are your opening hours?", ("Tuesday", "Saturday"), "off")
NO_SMOKE = smoke.Expect(smoke.OTHER_QUESTION, (), "auto")


def test_the_shop_in_auto_mode_passes_with_an_answer_that_says_both_days() -> None:
    assert all(smoke.judge_decision(ANSWERED, [HOURS], SHOP_AUTO))


def test_an_answer_missing_an_expected_phrase_fails_and_says_which(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert not all(smoke.judge_decision(ANSWERED, ["We open on Tuesdays."], SHOP_AUTO))
    assert "missing 'Saturday'" in capsys.readouterr().out


def test_expected_phrases_ignore_case_accents_and_spacing() -> None:
    vietnamese = smoke.Expect("Mấy giờ mở cửa?", ("thứ  Ba", "Đường"), "auto")
    assert all(smoke.judge_decision(ANSWERED, ["Mở cửa THỨ BA, số 1 đường Lê Lợi."], vietnamese))


def test_in_auto_mode_a_hand_off_fails_even_with_its_holding_message() -> None:
    assert not all(smoke.judge_decision(HANDED_OFF, HOLDING, SHOP_AUTO))


def test_the_shop_in_draft_mode_passes_with_an_answer_held_with_its_sources() -> None:
    assert all(smoke.judge_decision(HELD, [], SHOP_DRAFT))


def test_the_shop_in_draft_mode_fails_when_the_question_is_handed_off() -> None:
    assert not all(smoke.judge_decision(HANDED_OFF, HOLDING, SHOP_DRAFT))


def test_the_shop_in_draft_mode_fails_when_the_held_answer_keeps_no_source() -> None:
    record = {**HELD, "sources": []}
    assert not all(smoke.judge_decision(record, [], SHOP_DRAFT))


def test_a_held_answer_that_still_reached_the_visitor_fails() -> None:
    assert not all(smoke.judge_decision(HELD, ["We open at nine."], SHOP_DRAFT))


def test_off_mode_and_a_client_with_no_smoke_question_accept_a_hand_off() -> None:
    assert all(smoke.judge_decision(HANDED_OFF, HOLDING, SHOP_OFF))
    assert all(smoke.judge_decision(HANDED_OFF, HOLDING, NO_SMOKE))


def test_a_hand_off_whose_holding_message_never_arrived_fails_even_when_lenient() -> None:
    assert not all(smoke.judge_decision(HANDED_OFF, [], NO_SMOKE))


# The gate of a model change (smoke.py --models): a console key replace or a
# reorder that leaves no model route answering must fail its check, so the
# change is reverted, even for a client with no [smoke] table.
GATE_NO_SMOKE = smoke.Expect(smoke.OTHER_QUESTION, (), "auto", models=True)
IDENTITY_ANSWER = {
    "decision": "answered",
    "category": IDENTITY,
    "classifier": IDENTITY,
    "delivery": "sent",
    "sources": [],
}
# A guard handed it to a person before any model was asked.
GUARDED = {**HANDED_OFF, "classifier": "", "guard": "injection"}


@pytest.mark.parametrize(
    ("record", "replies", "why"),
    [
        (HANDED_OFF, HOLDING, "no model route answered: the classifier was unavailable"),
        (IDENTITY_ANSWER, ["I am an automated assistant."], "no model was asked"),
        (GUARDED, HOLDING, "no model was asked"),
    ],
)
def test_a_model_changes_gate_fails_a_message_no_model_route_classified(
    capsys: pytest.CaptureFixture[str], record: dict[str, Any], replies: list[str], why: str
) -> None:
    assert not all(smoke.judge_decision(record, replies, GATE_NO_SMOKE))
    out = capsys.readouterr().out.splitlines()
    assert f"FAIL website: a model route classified the message ({why})" in out


def test_a_model_changes_gate_passes_a_hand_off_a_model_route_decided() -> None:
    assert all(smoke.judge_decision({**HANDED_OFF, "classifier": MODEL}, HOLDING, GATE_NO_SMOKE))


def test_a_reply_that_names_a_source_fails() -> None:
    assert not all(smoke.judge_decision(ANSWERED, [HOURS + " (QCW-01)"], SHOP_AUTO))


def test_the_question_comes_from_the_clients_smoke_table(tmp_path: Path) -> None:
    client = tmp_path / "client.toml"
    client.write_text(
        '[delivery]\nmode = "draft"\n[smoke]\nquestion = "When?"\nanswer_contains = ["noon"]\n'
    )
    assert smoke.expectation(str(client), "") == smoke.Expect("When?", ("noon",), "draft")
    assert smoke.expectation(str(client), "auto").mode == "auto"
    client.write_text('[delivery]\nmode = "auto"\n')
    assert smoke.expectation(str(client), "") == smoke.Expect(smoke.OTHER_QUESTION, (), "auto")


def test_the_one_question_form_asks_one_question_named_as_before(tmp_path: Path) -> None:
    client = tmp_path / "client.toml"
    client.write_text('[smoke]\nquestion = "When?"\nanswer_contains = ["noon"]\n')
    assert smoke.expectations(str(client), "auto") == [smoke.Expect("When?", ("noon",), "auto")]
    assert smoke.expectations("", "auto") == [smoke.Expect(smoke.OTHER_QUESTION, (), "auto")]


TWO_QUESTIONS = """
[smoke]
question = "When do you open?"
answer_contains = ["Tuesday"]

[[smoke.questions]]
question = "What events are coming up?"
answer_contains = ["Tet", "festival"]
"""


def test_every_smoke_question_is_asked_in_order_and_numbered(tmp_path: Path) -> None:
    client = tmp_path / "client.toml"
    client.write_text(TWO_QUESTIONS)
    assert smoke.expectations(str(client), "auto") == [
        smoke.Expect("When do you open?", ("Tuesday",), "auto", ", question 1"),
        smoke.Expect("What events are coming up?", ("Tet", "festival"), "auto", ", question 2"),
    ]
    client.write_text(
        TWO_QUESTIONS.replace('[smoke]\nquestion = "When do you open?"\n', "[smoke]\n")
    )
    assert smoke.expectations(str(client), "draft") == [
        smoke.Expect("What events are coming up?", ("Tet", "festival"), "draft")
    ]


def test_the_bundled_shop_names_its_smoke_question() -> None:
    expect = smoke.expectation(str(ROOT / "deploy" / "demo" / "client" / "client.toml"), "")
    assert expect.strict
    assert expect.mode == "auto"


def test_a_meta_webhook_is_signed_the_way_meta_signs_it(monkeypatch: pytest.MonkeyPatch) -> None:
    inbox = smoke.Inbox(7, "Page", "Messenger", "1234")
    path, body = smoke.meta_webhook(inbox, "inbox-core-check-ab", "When?")
    assert path == "/bot"
    sent = json.loads(body)
    assert sent["object"] == "page"
    assert sent["entry"][0]["id"] == "1234"
    message = sent["entry"][0]["messaging"][0]
    assert (message["sender"], message["recipient"]) == (
        {"id": "inbox-core-check-ab"},
        {"id": "1234"},
    )
    assert message["message"]["text"] == "When?"
    headers = smoke.signed("secret", body)
    digest = hmac.new(b"secret", body, hashlib.sha256).hexdigest()
    assert headers["X-Hub-Signature-256"] == f"sha256={digest}"
    assert headers["X-Hub-Signature"].startswith("sha1=")
    instagram = smoke.Inbox(8, "ig", "Instagram", "1784")
    path, body = smoke.meta_webhook(instagram, "inbox-core-check-ab", "When?")
    assert (path, json.loads(body)["object"]) == ("/webhooks/instagram", "instagram")


def test_a_whatsapp_webhook_is_what_the_cloud_api_posts_and_chatwoot_reads() -> None:
    # Meta's WhatsApp Cloud API payload and Chatwoot v4.20.3's route
    # (config/routes.rb: POST webhooks/whatsapp/:phone_number), signed with sha256 only.
    inbox = smoke.Inbox(9, "Line", "WhatsApp", "104005", phone_number="+61255501234")
    path, body = smoke.whatsapp_webhook(inbox, "155501042", "inbox-core-check-ab", "When?")
    assert path == "/webhooks/whatsapp/%2B61255501234"
    sent = json.loads(body)
    assert sent["object"] == "whatsapp_business_account"
    value = sent["entry"][0]["changes"][0]["value"]
    assert value["metadata"] == {
        "display_phone_number": "61255501234",
        "phone_number_id": "104005",
    }
    assert value["contacts"] == [{"profile": {"name": "inbox-core-check-ab"}, "wa_id": "155501042"}]
    (message,) = value["messages"]
    assert (message["from"], message["type"], message["text"]) == (
        "155501042",
        "text",
        {"body": "When?"},
    )


def test_every_whatsapp_check_comes_from_a_number_reserved_for_fiction(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    edge = Edge()
    try:
        args = argparse.Namespace(chat=f"{edge.origin}/chat", timeout=1, strict=False)
        owner = smoke.Owner(f"{edge.origin}/chat", 1, "token")
        run = smoke.Run(args, HOURS_Q, owner, questions=(HOURS_Q, EVENTS_Q))
        smoke.meta(
            run,
            smoke.Inbox(
                5, "Line", "WhatsApp", "104005", phone_number="+61255501234", app_secret="wa"
            ),
        )
    finally:
        edge.close()
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("FAIL WhatsApp (Line), question 1: Chatwoot takes the signed webhook")
    numbers = [
        json.loads(body)["entry"][0]["changes"][0]["value"]["messages"][0]["from"]
        for _, body in edge.posted
    ]
    assert len(numbers) == 2
    # +1 202 555 0100 to 0199: reserved for fiction, so no customer has one.
    assert all(re.fullmatch(r"120255501\d\d", n) for n in numbers)


@pytest.mark.parametrize(
    ("strict", "result", "start"), [(False, True, "warn"), (True, False, "FAIL")]
)
def test_a_whatsapp_inbox_with_no_app_secret_in_chatwoot_warns_and_fails_only_when_strict(
    capsys: pytest.CaptureFixture[str], strict: bool, result: bool, start: str
) -> None:
    run = meta_run(strict=strict)
    smoke.meta(run, smoke.Inbox(5, "Line", "WhatsApp", "104005", phone_number="+61255501234"))
    assert run.results == [result]
    (line,) = capsys.readouterr().out.splitlines()
    assert line.startswith(f"{start} WhatsApp (Line): ")
    assert "no app secret in the inbox's settings in Chatwoot" in line


def test_only_a_whatsapp_cloud_inbox_is_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    listing = {
        "payload": [
            {"id": 1, "name": "Cloud", "channel_type": "Channel::Whatsapp",
             "provider": "whatsapp_cloud", "phone_number": "+61255501234",
             "provider_config": {"phone_number_id": "104005", "app_secret": "wa-secret"}},
            {"id": 2, "name": "Other", "channel_type": "Channel::Whatsapp",
             "provider": "default", "phone_number": "+61255505678"},
        ]
    }  # fmt: skip
    owner = smoke.Owner("http://127.0.0.1:9", 1, "token")
    monkeypatch.setattr(owner, "call", lambda *a, **k: smoke.Reply(200, listing, {}))
    (found,) = owner.inboxes()
    assert (found.id, found.channel, found.meta_id, found.phone_number, found.app_secret) == (
        1,
        "WhatsApp",
        "104005",
        "+61255501234",
        "wa-secret",
    )


META_SETTINGS = (
    "FB_APP_SECRET",
    "INSTAGRAM_APP_SECRET",
    "INSTAGRAM_UNIFIED_APP_SECRET",
    "INSTAGRAM_CONFIGURATION_ID",
)


def test_each_channel_signs_with_the_secret_the_seed_gives_chatwoot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # deploy/chatwoot/seed_installation.rb: with INSTAGRAM_CONFIGURATION_ID, Unified Login with
    # INSTAGRAM_UNIFIED_APP_SECRET or else FB_APP_SECRET; without it, Instagram Login.
    for name in META_SETTINGS:
        monkeypatch.delenv(name, raising=False)
    assert smoke.meta_secret("Messenger") == ("", "FB_APP_SECRET")
    monkeypatch.setenv("FB_APP_SECRET", "fb")
    monkeypatch.setenv("INSTAGRAM_APP_SECRET", "instagram-login")
    assert smoke.meta_secret("Messenger") == ("fb", "FB_APP_SECRET")
    assert smoke.meta_secret("Instagram") == ("instagram-login", "INSTAGRAM_APP_SECRET")
    monkeypatch.setenv("INSTAGRAM_CONFIGURATION_ID", "123456")
    assert smoke.meta_secret("Instagram") == ("fb", "FB_APP_SECRET")
    monkeypatch.setenv("INSTAGRAM_UNIFIED_APP_SECRET", "unified")
    assert smoke.meta_secret("Instagram") == ("unified", "INSTAGRAM_UNIFIED_APP_SECRET")


def meta_run(*, strict: bool = False) -> Any:
    """A run whose owner is never reached: the checks below stop before Chatwoot."""
    args = argparse.Namespace(chat="http://127.0.0.1:9", timeout=1, strict=strict)
    return smoke.Run(args, SHOP_AUTO, smoke.Owner("http://127.0.0.1:9", 1, "token"))


RECONNECT = smoke.Inbox(2, "Page", "Messenger", "1234", reauthorization_required=True)


def test_a_gate_warns_and_passes_on_an_inbox_chatwoot_must_reconnect_to_meta(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = meta_run()
    smoke.meta(run, RECONNECT)
    assert run.results == [True]
    (line,) = capsys.readouterr().out.splitlines()
    assert line.startswith("warn Messenger (Page): ")
    assert "Chatwoot needs it reconnected to Meta" in line


def test_a_strict_check_fails_on_an_inbox_chatwoot_must_reconnect_to_meta(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = meta_run(strict=True)
    smoke.meta(run, RECONNECT)
    assert run.results == [False]
    (line,) = capsys.readouterr().out.splitlines()
    assert line.startswith("FAIL Messenger (Page): ")
    assert "Chatwoot needs it reconnected to Meta" in line


@pytest.mark.parametrize(
    ("strict", "result", "start"), [(False, True, "warn"), (True, False, "FAIL")]
)
def test_an_inbox_with_no_app_secret_names_the_setting_and_fails_only_when_strict(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    strict: bool,
    result: bool,
    start: str,
) -> None:
    for name in META_SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("INSTAGRAM_CONFIGURATION_ID", "123456")
    run = meta_run(strict=strict)
    smoke.meta(run, smoke.Inbox(3, "ig", "Instagram", "1784"))
    assert run.results == [result]
    (line,) = capsys.readouterr().out.splitlines()
    assert line.startswith(f"{start} Instagram (ig): ")
    assert "no INSTAGRAM_UNIFIED_APP_SECRET or FB_APP_SECRET in the settings" in line


HOURS_Q = smoke.Expect("When do you open?", ("Tuesday",), "auto", ", question 1")
EVENTS_Q = smoke.Expect("What events are coming up?", ("Tet",), "auto", ", question 2")


def test_each_question_is_its_own_visitor_judged_by_its_own_phrases(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[str] = []
    answers = {"When do you open?": HOURS, "What events are coming up?": "Nothing planned."}

    class FakeVisitor:
        def __init__(self, chat: str, token: str, name: str) -> None:
            self.question = ""
            self.refused = ""

        def ask(self, question: str) -> int:
            asked.append(question)
            self.question = question
            return len(asked)

        def replies(self) -> list[str]:
            return [answers[self.question]]

    monkeypatch.setattr(smoke, "Visitor", FakeVisitor)
    monkeypatch.setattr(smoke, "audit_records", lambda *_: [ANSWERED])
    args = argparse.Namespace(
        chat="http://127.0.0.1:9", website_token="t", timeout=1, compose_project="p",
        compose_env_file="f", inbox_id=0,
    )  # fmt: skip
    run = smoke.Run(args, HOURS_Q, None, questions=(HOURS_Q, EVENTS_Q))
    smoke.website(run)
    out = capsys.readouterr().out.splitlines()
    assert asked == ["When do you open?", "What events are coming up?"]
    assert (
        "ok   website, question 1: the answer says what the client's [smoke] table expects" in out
    )
    assert (
        "FAIL website, question 2: the answer says what the client's [smoke] table expects"
        " (missing 'Tet')" in out
    )
    assert not all(run.results)


def test_each_question_goes_to_every_meta_inbox_from_its_own_sender(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FB_APP_SECRET", "fb")
    edge = Edge()
    try:
        args = argparse.Namespace(chat=f"{edge.origin}/chat", timeout=1, strict=False)
        owner = smoke.Owner(f"{edge.origin}/chat", 1, "token")
        run = smoke.Run(args, HOURS_Q, owner, questions=(HOURS_Q, EVENTS_Q))
        smoke.meta(run, smoke.Inbox(4, "Page", "Messenger", "1234"))
    finally:
        edge.close()
    out = capsys.readouterr().out.splitlines()
    assert out == [
        "FAIL Messenger (Page), question 1: Chatwoot takes the signed webhook (HTTP 404)",
        "FAIL Messenger (Page), question 2: Chatwoot takes the signed webhook (HTTP 404)",
    ]
    sent = [json.loads(body)["entry"][0]["messaging"][0] for path, body in edge.posted]
    assert [m["message"]["text"] for m in sent] == [HOURS_Q.question, EVENTS_Q.question]
    senders = {m["sender"]["id"] for m in sent}
    assert len(senders) == 2
    assert all(sender.startswith("inbox-core-check-") for sender in senders)


def test_an_inbox_to_reconnect_warns_once_whatever_the_questions(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = meta_run()
    run.questions = (HOURS_Q, EVENTS_Q)
    smoke.meta(run, RECONNECT)
    assert run.results == [True]
    assert len(capsys.readouterr().out.splitlines()) == 1


def test_an_inbox_chatwoot_gives_no_meta_id_fails_even_in_a_gate(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FB_APP_SECRET", "fb")
    run = meta_run()
    smoke.meta(run, smoke.Inbox(4, "Page", "Messenger", ""))
    assert run.results == [False]
    assert "Chatwoot gives no Meta id" in capsys.readouterr().out


class Edge:
    """The demo's public hosts behind a stand-in for Cloudflare, on loopback.

    Like Cloudflare's Browser Integrity Check, the edge refuses any request whose
    User-Agent contains ``Python-urllib`` with 403 and Cloudflare's error 1010,
    before it reaches the bundle; with ``refuse_all`` it refuses every request
    that way. Behind it the page, Chatwoot's API and the draft tab answer 200,
    every other path 404, unless ``statuses`` names another status for a path.
    """

    def __init__(self, *, refuse_all: bool = False, statuses: dict[str, int] | None = None) -> None:
        answers = {"/page": 200, "/chat/api": 200, "/bot/tab": 200, **(statuses or {})}
        posted: list[tuple[str, bytes]] = []
        self.posted = posted
        """Every POST that reached the bundle behind the edge: its path and body."""

        class Handler(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                if refuse_all or "Python-urllib" in self.headers.get("User-Agent", ""):
                    self._send(403, b"error code: 1010", server="cloudflare")
                    return
                status = answers.get(self.path.split("?")[0], 404)
                self._send(status, b"<p>This is a demo</p>" if self.path == "/page" else b"{}")

            def _send(self, status: int, body: bytes, server: str = "") -> None:
                self.send_response_only(status)
                if server:
                    self.send_header("Server", server)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                self._answer()

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if "Python-urllib" not in self.headers.get("User-Agent", ""):
                    posted.append((self.path, body))
                self._answer()

            def log_message(self, *args: object) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.origin = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def run_smoke(
    edge: Edge,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *more: str,
) -> list[str]:
    """Run the smoke test against ``edge`` as another client's bundle: its output lines."""
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "smoke.py",
            "--page",
            f"{edge.origin}/page",
            "--chat",
            f"{edge.origin}/chat",
            "--bot",
            f"{edge.origin}/bot",
            "--website-token",
            "not-a-real-token",
            "--compose-project",
            "not-a-project",
            "--compose-env-file",
            "not-a-file",
            "--timeout",
            "1",
            *more,
        ],
    )
    try:
        smoke.main()
    finally:
        edge.close()
    return capsys.readouterr().out.splitlines()


ROUTE_CHECKS = [
    "the visitor's page loads",
    "Chatwoot answers",
    "the draft tab is served",
    "inbox-core /healthz is not public",
    "inbox-core /metrics is not public",
    "inbox-core /chatwoot/webhook/anything is not public",
    "Chatwoot's super admin is not public",
]


def test_every_route_check_gets_past_an_edge_that_refuses_python_urllib(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lines = run_smoke(Edge(), monkeypatch, capsys)
    assert lines[: len(ROUTE_CHECKS)] == [f"ok   {name}" for name in ROUTE_CHECKS]


def test_a_check_refused_by_cloudflare_says_the_status_and_cloudflare_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lines = run_smoke(Edge(refuse_all=True), monkeypatch, capsys)
    assert "FAIL the visitor's page loads (HTTP 403 from cloudflare, error 1010)" in lines
    assert (
        "FAIL website: a visitor's question is taken (HTTP 403 from cloudflare, error 1010)"
        in lines
    )


def test_a_check_the_origin_failed_says_its_status(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lines = run_smoke(Edge(statuses={"/bot/healthz": 200}), monkeypatch, capsys)
    assert "FAIL inbox-core /healthz is not public (HTTP 200)" in lines


def test_a_question_that_was_not_taken_says_why_nothing_was_decided(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lines = run_smoke(Edge(), monkeypatch, capsys)
    assert "FAIL website: a visitor's question is taken (HTTP 404)" in lines
    assert "FAIL website: the service decided what to do with it (no question was taken)" in lines


def test_a_failed_question_says_which_when_the_client_names_several(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    client = tmp_path / "client.toml"
    client.write_text(TWO_QUESTIONS)
    lines = run_smoke(Edge(), monkeypatch, capsys, "--client-toml", str(client))
    assert "     asking the client's 2 questions on each channel" in lines
    for n in (1, 2):
        assert f"FAIL website, question {n}: a visitor's question is taken (HTTP 404)" in lines


class HoldingVisitor:
    """A visitor whose question is taken and who is sent the holding message."""

    def __init__(self, chat: str, token: str, name: str) -> None:
        self.refused = ""

    def ask(self, question: str) -> int:
        return 41

    def replies(self) -> list[str]:
        return HOLDING


@pytest.mark.parametrize(("flags", "judged"), [(("--models",), True), ((), False)])
def test_only_a_model_changes_gate_asks_that_a_model_route_classified_each_message(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flags: tuple[str, ...],
    judged: bool,
) -> None:
    monkeypatch.delenv("CHATWOOT_ADMIN_TOKEN", raising=False)
    monkeypatch.setattr(smoke, "Visitor", HoldingVisitor)
    monkeypatch.setattr(smoke, "service_modes", lambda *_: None)
    monkeypatch.setattr(smoke, "audit_records", lambda *_: [HANDED_OFF])
    lines = run_smoke(Edge(), monkeypatch, capsys, *flags)
    asked = [line for line in lines if "a model route classified the message" in line]
    assert asked == (
        [
            "FAIL website: a model route classified the message"
            " (no model route answered: the classifier was unavailable)"
        ]
        if judged
        else []
    )


MODES_REPORT = {
    "every_channel": {"mode": "draft", "from": "override global", "said": "the runtime setting"},
    "channels": {
        "web_widget": {"mode": "auto", "from": "override channel web_widget", "said": "web"},
        "messenger": {"mode": "draft", "from": "override global", "said": "every channel"},
    },
    "inboxes": [
        {"id": 1, "channel": "web_widget", "channel_type": "Channel::WebWidget", "mode": "auto",
         "from": "override channel web_widget", "said": "the runtime setting for the website chat"},
        {"id": 5, "channel": "messenger", "channel_type": "Channel::FacebookPage", "mode": "draft",
         "from": "client inbox 5", "said": "the client's setting for inbox 5"},
    ],
}  # fmt: skip


def modes_run(
    monkeypatch: pytest.MonkeyPatch, report: dict[str, Any] | None
) -> tuple[Any, list[list[tuple[int, str]]]]:
    asked: list[list[tuple[int, str]]] = []

    def modes(project: str, env_file: str, inboxes: list[tuple[int, str]]) -> Any:
        asked.append(inboxes)
        return report

    monkeypatch.setattr(smoke, "service_modes", modes)
    args = argparse.Namespace(
        chat="http://127.0.0.1:9", timeout=1, strict=False, compose_project="p",
        compose_env_file="f", inbox_id=1,
    )  # fmt: skip
    return smoke.Run(args, SHOP_DRAFT, None), asked


def test_each_inbox_is_expected_in_the_mode_the_service_gives_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run, asked = modes_run(monkeypatch, MODES_REPORT)
    run.ask_modes([(1, "Channel::WebWidget"), (5, "Channel::FacebookPage"), (0, "x")])
    assert asked == [[(1, "Channel::WebWidget"), (5, "Channel::FacebookPage")]]
    assert run.results == [True]
    # The website chat answers while the Messenger inbox holds a draft, in one bundle.
    assert run.expect_in(1).mode == "auto"
    assert run.expect_in(5).mode == "draft"
    assert run.expect_in(0).mode == "auto"
    assert run.expect_in(9) == SHOP_DRAFT


def test_a_service_that_cannot_say_fails_and_the_bundles_mode_is_expected(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run, _ = modes_run(monkeypatch, None)
    run.ask_modes([(1, "Channel::WebWidget")])
    assert run.results == [False]
    assert "FAIL the service says each inbox's delivery mode" in capsys.readouterr().out
    assert run.expect_in(1) == SHOP_DRAFT


@pytest.mark.parametrize(
    ("recorded", "passes"),
    [
        ({"mode": "auto", "mode_from": "override channel web_widget"}, True),
        ({"mode": "auto", "mode_from": "client global"}, False),
        ({"mode": "draft", "mode_from": "override channel web_widget"}, False),
        ({}, False),
    ],
)
def test_the_audit_record_must_say_the_inboxs_own_mode(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    recorded: dict[str, str],
    passes: bool,
) -> None:
    run, _ = modes_run(monkeypatch, MODES_REPORT)
    run.ask_modes([(1, "Channel::WebWidget")])
    monkeypatch.setattr(smoke, "audit_records", lambda *_: [{**ANSWERED, **recorded}])
    run.decided("website", 20, lambda: [HOURS], 1)
    out = capsys.readouterr().out
    assert "website: in auto mode, the runtime setting for the website chat" in out
    line = next(x for x in out.splitlines() if "handled in the inbox's own mode" in x)
    assert line.startswith("ok  " if passes else "FAIL")
    # The answer is judged as an automatic one, whatever the bundle's --mode said.
    assert "website: the question is answered" in out


def test_show_modes_prints_every_channel_and_inbox(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(smoke, "service_modes", lambda *_: MODES_REPORT)
    monkeypatch.setattr(
        smoke.Owner,
        "every_inbox",
        lambda self: [(1, "Web  site", "Channel::WebWidget"), (5, "Page", "Channel::FacebookPage")],
    )
    monkeypatch.setenv("CHATWOOT_ADMIN_TOKEN", "token")
    args = argparse.Namespace(
        chat="http://127.0.0.1:9", account_id=1, compose_project="p", compose_env_file="f"
    )
    assert smoke.show_modes(args) == 0
    assert capsys.readouterr().out.splitlines() == [
        "modes_every_channel=draft (the runtime setting)",
        "modes_channel_messenger=draft (every channel)",
        "modes_channel_web_widget=auto (web)",
        "modes_inbox_1=auto (the runtime setting for the website chat); Web site, web_widget",
        "modes_inbox_5=draft (the client's setting for inbox 5); Page, messenger",
    ]


def test_show_modes_says_when_the_service_cannot(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(smoke, "service_modes", lambda *_: None)
    monkeypatch.delenv("CHATWOOT_ADMIN_TOKEN", raising=False)
    args = argparse.Namespace(
        chat="http://127.0.0.1:9", account_id=1, compose_project="p", compose_env_file="f"
    )
    assert smoke.show_modes(args) == 1
    assert capsys.readouterr().out.splitlines() == [
        "modes_inboxes=unknown (no CHATWOOT_ADMIN_TOKEN and --account-id to list them)",
        "modes=unknown (the service could not say: is it running?)",
    ]


def test_the_questions_asked_are_the_ones_the_running_service_gives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A console change to a known question moves it away from the deployed file.
    client = tmp_path / "client.toml"
    client.write_text(TWO_QUESTIONS)
    live = [{"question": "Where are you?", "answer_contains": ["Hanoi"]}]
    monkeypatch.setattr(smoke, "service_questions", lambda *_: live)
    asked: list[tuple[str, ...]] = []
    monkeypatch.setattr(smoke, "website", lambda run: asked.append(run.questions))
    lines = run_smoke(Edge(), monkeypatch, capsys, "--client-toml", str(client))
    assert "ok   the service says its known questions" in lines
    assert asked == [(smoke.Expect("Where are you?", ("Hanoi",), "off"),)]


def test_a_service_that_cannot_give_its_questions_fails_and_the_file_is_asked_instead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    client = tmp_path / "client.toml"
    client.write_text(TWO_QUESTIONS)
    monkeypatch.setattr(smoke, "service_questions", lambda *_: None)
    lines = run_smoke(Edge(), monkeypatch, capsys, "--client-toml", str(client))
    assert any(line.startswith("FAIL the service says its known questions") for line in lines)
    assert "     asking the client's 2 questions on each channel" in lines


def test_the_services_questions_replace_the_files_whole(tmp_path: Path) -> None:
    client = tmp_path / "client.toml"
    client.write_text(TWO_QUESTIONS)
    live = [
        {"question": "Where are you?", "answer_contains": ["Hanoi"]},
        {"question": "When?", "answer_contains": ["noon", "Tuesday"]},
    ]
    assert smoke.expectations(str(client), "auto", live) == [
        smoke.Expect("Where are you?", ("Hanoi",), "auto", ", question 1"),
        smoke.Expect("When?", ("noon", "Tuesday"), "auto", ", question 2"),
    ]
    assert smoke.expectations(str(client), "auto", []) == [
        smoke.Expect(smoke.OTHER_QUESTION, (), "auto")
    ]


def test_service_questions_reads_the_json_line_the_command_prints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    done = subprocess.CompletedProcess(
        [], 0, 'INFO starting\n[{"answer_contains": ["Hanoi"], "question": "Where?"}]\n', ""
    )
    monkeypatch.setattr(smoke, "compose_exec", lambda *_: done)
    wanted = [{"answer_contains": ["Hanoi"], "question": "Where?"}]
    assert smoke.service_questions("p", "f") == wanted
    failed = subprocess.CompletedProcess([], 2, "[]\n", "usage")
    monkeypatch.setattr(smoke, "compose_exec", lambda *_: failed)
    assert smoke.service_questions("p", "f") is None


CHECK_SECRET = "s" * 40
"""The running service's INBOX_CORE_TAB_SECRET, which its check names are made with."""


def test_the_website_checks_visitor_is_named_by_the_running_service(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The service skips the send caps only for a check whose contact name it made.
    monkeypatch.setenv("INBOX_CORE_TAB_SECRET", CHECK_SECRET)
    assert service_main(["check-name"]) == 0
    printed = capsys.readouterr().out

    def in_the_service(project: str, env_file: str, *command: str) -> Any:
        said = printed if command[-1] == "check-name" else ""
        return subprocess.CompletedProcess(command, 0 if said else 1, said, "")

    named: list[str] = []

    class NamedVisitor(HoldingVisitor):
        def __init__(self, chat: str, token: str, name: str) -> None:
            super().__init__(chat, token, name)
            named.append(name)

    monkeypatch.delenv("CHATWOOT_ADMIN_TOKEN", raising=False)
    monkeypatch.setattr(smoke, "compose_exec", in_the_service)
    monkeypatch.setattr(smoke, "Visitor", NamedVisitor)
    monkeypatch.setattr(smoke, "audit_records", lambda *_: [HANDED_OFF])
    run_smoke(Edge(), monkeypatch, capsys)
    (name,) = named
    assert CheckNames(CHECK_SECRET).proven(name)


def test_a_service_that_makes_no_check_names_gets_a_plain_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A service from before the command, which takes any name with the prefix as a check.
    older = subprocess.CompletedProcess(
        [], 2, "", "python -m inbox_core.chatwoot: error: argument command: invalid choice"
    )
    monkeypatch.setattr(smoke, "compose_exec", lambda *_: older)
    assert re.fullmatch(r"inbox-core-check-[0-9a-f]{16}", smoke.check_name("p", "f"))
