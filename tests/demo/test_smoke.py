"""deploy/demo/smoke.py: what the deploy gate accepts when answers are held for a person.

The records are shaped as the service's audit log writes them
(inbox_core.pipeline.AuditRecord): ``decision`` is ``answered``, ``answer_held``
or ``handed_off``, and ``delivery`` is ``held`` or ``sent``.
"""

from __future__ import annotations

import importlib.util
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType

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
# The classifier could not be reached: the visitor gets the holding message.
HANDED_OFF = {"decision": "handed_off", "delivery": "sent", "sources": []}
HOLDING = ["Thanks for your message. A person will get back to you soon."]


def test_the_shop_in_draft_mode_passes_with_an_answer_held_with_its_sources() -> None:
    assert all(smoke.judge_decision(HELD, [], "QCW-", held=True))


def test_the_shop_in_draft_mode_fails_when_the_question_is_handed_off() -> None:
    assert not all(smoke.judge_decision(HANDED_OFF, HOLDING, "QCW-", held=True))


def test_the_shop_in_draft_mode_fails_when_the_held_answer_keeps_no_shop_source() -> None:
    record = {**HELD, "sources": ["other-1"]}
    assert not all(smoke.judge_decision(record, [], "QCW-", held=True))


def test_a_held_answer_that_still_reached_the_visitor_fails() -> None:
    assert not all(smoke.judge_decision(HELD, ["We open at nine."], "QCW-", held=True))


def test_off_mode_and_another_client_accept_a_hand_off_with_its_holding_message() -> None:
    assert all(smoke.judge_decision(HANDED_OFF, HOLDING, "QCW-"))
    assert all(smoke.judge_decision(HANDED_OFF, HOLDING, ""))


def test_a_hand_off_whose_holding_message_never_arrived_fails_even_when_lenient() -> None:
    assert not all(smoke.judge_decision(HANDED_OFF, [], ""))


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
            "--other-client",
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
    assert "FAIL a visitor's question is taken (HTTP 403 from cloudflare, error 1010)" in lines


def test_a_check_the_origin_failed_says_its_status(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lines = run_smoke(Edge(statuses={"/bot/healthz": 200}), monkeypatch, capsys)
    assert "FAIL inbox-core /healthz is not public (HTTP 200)" in lines


def test_a_question_that_was_not_taken_says_why_nothing_was_decided(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lines = run_smoke(Edge(), monkeypatch, capsys)
    assert "FAIL a visitor's question is taken (HTTP 404)" in lines
    assert "FAIL the service decided what to do with it (no question was taken)" in lines
