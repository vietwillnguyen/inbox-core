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
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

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

HELD = {"decision": "answer_held", "delivery": "held", "sources": ["QCW-hours"]}
ANSWERED = {"decision": "answered", "delivery": "sent", "sources": ["QCW-01"]}
# The classifier could not be reached: the visitor gets the holding message.
HANDED_OFF = {"decision": "handed_off", "delivery": "sent", "sources": []}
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


META_SETTINGS = (
    "FB_APP_SECRET",
    "INSTAGRAM_APP_SECRET",
    "INSTAGRAM_UNIFIED_APP_SECRET",
    "INSTAGRAM_CONFIGURATION_ID",
)


def test_each_channel_signs_with_the_secret_the_seed_gives_chatwoot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # deploy/chatwoot/seed.rb: with INSTAGRAM_CONFIGURATION_ID, Unified Login with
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
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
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
    edge: Edge, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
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
