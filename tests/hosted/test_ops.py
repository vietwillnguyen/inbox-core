"""deploy/hosted/ops.py: the alert and report decisions of the multi-client host.

Source: the plan's alerts (50 and 80 percent spend, daily summary, monthly report,
host memory and disk at 80 percent) and its rule that an alert carries fixed
phrases, names and numbers, never message text.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import ModuleType
from typing import ClassVar

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "hosted" / "ops.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("hosted_ops", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["hosted_ops"] = module
    spec.loader.exec_module(module)
    return module


ops = _load()


class Listener:
    """A local webhook that answers each request with the next status in ``statuses``."""

    def __init__(self, statuses: list[int]) -> None:
        self.bodies: list[dict[str, object]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers["Content-Length"])
                outer.bodies.append(json.loads(self.rfile.read(length)))
                self.send_response(statuses[min(len(outer.bodies), len(statuses)) - 1])
                self.end_headers()

            def log_message(self, *args: object) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/hook"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def listener(request: pytest.FixtureRequest) -> object:
    made = Listener(getattr(request, "param", [204]))
    yield made
    made.close()


class TestSpendAlerts:
    def test_each_threshold_is_due_once_a_day(self, tmp_path: Path) -> None:
        state = tmp_path / "spend.json"
        assert ops.spend_due(state, "2026-12-21", 8.0, 3.9) == []
        assert ops.spend_due(state, "2026-12-21", 8.0, 4.0) == [50]
        ops.spend_mark(state, "2026-12-21", 50)
        assert ops.spend_due(state, "2026-12-21", 8.0, 4.5) == []
        assert ops.spend_due(state, "2026-12-21", 8.0, 6.4) == [80]
        ops.spend_mark(state, "2026-12-21", 80)
        assert ops.spend_due(state, "2026-12-21", 8.0, 9.0) == []
        assert ops.spend_due(state, "2026-12-22", 8.0, 9.0) == [50, 80]

    def test_a_jump_past_both_thresholds_sends_both(self, tmp_path: Path) -> None:
        assert ops.spend_due(tmp_path / "s.json", "2026-12-21", 5.0, 5.0) == [50, 80]

    def test_no_cap_means_no_alert(self, tmp_path: Path) -> None:
        assert ops.spend_due(tmp_path / "s.json", "2026-12-21", 0, 100.0) == []

    def test_a_damaged_state_file_alerts_again_rather_than_never(self, tmp_path: Path) -> None:
        state = tmp_path / "s.json"
        state.write_text("{not json")
        assert ops.spend_due(state, "2026-12-21", 8.0, 4.0) == [50]

    def test_the_text_holds_the_name_and_numbers_only(self) -> None:
        assert ops.spend_text("alpine", 80, 8.0, 6.5) == (
            "inbox-core alpine: model spend has reached 80 percent of the daily cap "
            "(6.50 of 8.00 US dollars)"
        )


class TestReportsText:
    COUNTS: ClassVar[dict[str, int]] = {
        "messages": 14,
        "answered": 9,
        "held": 2,
        "handed_off": 3,
        "drafts_sent_as_written": 1,
    }

    def test_the_summary_line(self) -> None:
        assert ops.summary_text("alpine", "summary for 2026-12-21", self.COUNTS, "0.4") == (
            "inbox-core alpine: summary for 2026-12-21: 14 messages, 9 answered, 2 held, "
            "3 handed off, 1 drafts sent as written, cost 0.40 US dollars"
        )

    def test_an_unreadable_cost_is_said_not_guessed(self) -> None:
        assert ops.summary_text(
            "alpine", "monthly report for 2026-11", self.COUNTS, "unknown"
        ).endswith("cost not available")


class TestHostWatch:
    def test_alerts_above_eighty_once_and_says_when_it_recovers(self, tmp_path: Path) -> None:
        state = tmp_path / "w.json"
        assert ops.watch_due(state, "memory", 80) == ""
        assert ops.watch_due(state, "memory", 81) == "alert"
        ops.watch_mark(state, "memory", "alert")
        assert ops.watch_due(state, "memory", 95) == ""
        assert ops.watch_due(state, "disk", 95) == "alert"
        assert ops.watch_due(state, "memory", 80) == "recovered"
        ops.watch_mark(state, "memory", "recovered")
        assert ops.watch_due(state, "memory", 40) == ""

    def test_texts(self) -> None:
        assert ops.watch_text("host1", "disk", 83, "alert") == (
            "inbox-core hosted host1: disk is at 83 percent, above the 80 percent limit"
        )
        assert ops.watch_text("host1", "disk", 60, "recovered").endswith("is back to 60 percent")
        assert ops.outcome_text("host1", "alpine", "backed-up", "the archive was kept") == (
            "inbox-core hosted host1: client alpine: backed-up. the archive was kept"
        )


class TestPost:
    def test_sends_the_text_with_no_mentions(self, listener: Listener) -> None:
        assert ops.post(listener.url, "hello @everyone", sleep=0)
        assert listener.bodies == [
            {"content": "hello @everyone", "allowed_mentions": {"parse": []}}
        ]

    @pytest.mark.parametrize("listener", [[500, 204]], indirect=True)
    def test_retries_a_failed_send(self, listener: Listener) -> None:
        assert ops.post(listener.url, "again", sleep=0)
        assert len(listener.bodies) == 2

    @pytest.mark.parametrize("listener", [[500]], indirect=True)
    def test_gives_up_after_three_tries_without_raising(
        self, listener: Listener, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert not ops.post(listener.url, "x", sleep=0)
        assert len(listener.bodies) == 3
        assert listener.url not in capsys.readouterr().err

    def test_refuses_plain_http_off_loopback_and_nothing(self) -> None:
        assert not ops.post("http://example.com/hook", "x", sleep=0)
        assert not ops.post("", "x", sleep=0)


class TestWebhookAddresses:
    """Source: a client's alert address is the service's Apprise URL; its Discord forms work."""

    def test_the_discord_forms_are_accepted(self) -> None:
        hook = "https://discord.com/api/webhooks/123456/abc-DEF_9"
        assert ops.webhook_url(hook) == hook
        assert ops.webhook_url("discord://123456/abc-DEF_9") == hook
        assert ops.webhook_url("discord://123456/abc-DEF_9/") == hook

    @pytest.mark.parametrize(
        "address",
        [
            "https://hooks.slack.com/services/T000/B000/XXXX",
            "https://example.com/api/webhooks/123456/abc",
            "discord://abc/def",
            "http://discord.com/api/webhooks/123456/abc",
            "",
        ],
    )
    def test_any_other_address_is_refused(self, address: str) -> None:
        assert ops.webhook_url(address) is None

    def test_the_command_exits_three_and_sends_nothing_for_another_address(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("OPS_WEBHOOK_URL", "https://hooks.slack.com/services/T000/B000/XXXX")
        assert ops.main(["post", "words"]) == ops.REFUSED == 3
        assert "not a Discord webhook" in capsys.readouterr().err


class TestCommandLine:
    def test_post_reads_the_url_from_the_environment(
        self, listener: Listener, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("OPS_WEBHOOK_URL", listener.url)
        assert ops.main(["post", "fixed words"]) == 0
        assert listener.bodies[0]["content"] == "fixed words"

    def test_spend_flow_prints_percentages_and_marks_them(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        state = str(tmp_path / "s.json")
        assert ops.main(["spend-due", state, "2026-12-21", "10", "6"]) == 0
        assert capsys.readouterr().out.split() == ["50"]
        assert ops.main(["spend-mark", state, "2026-12-21", "50"]) == 0
        assert ops.main(["spend-due", state, "2026-12-21", "10", "6"]) == 0
        assert capsys.readouterr().out == ""
        assert ops.main(["spend-text", "alpine", "50", "10", "6"]) == 0
        assert "50 percent" in capsys.readouterr().out

    def test_summary_text_reads_counts_on_stdin(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        import io

        counts = {
            "messages": 1,
            "answered": 1,
            "held": 0,
            "handed_off": 0,
            "drafts_sent_as_written": 0,
        }
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(counts)))
        assert ops.main(["summary-text", "alpine", "summary for 2026-12-21", "1.5"]) == 0
        assert "1 messages, 1 answered" in capsys.readouterr().out

    def test_watch_commands_and_outcome_text(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        state = str(tmp_path / "w.json")
        assert ops.main(["watch-due", state, "disk", "90"]) == 0
        assert capsys.readouterr().out.strip() == "alert"
        assert ops.main(["watch-mark", state, "disk", "alert"]) == 0
        assert ops.main(["watch-text", "h", "disk", "90", "alert"]) == 0
        assert "disk is at 90 percent" in capsys.readouterr().out
        assert ops.main(["outcome-text", "h", "alpine", "check-failed", "detail"]) == 0
        assert "check-failed. detail" in capsys.readouterr().out

    def test_bad_input_is_refused_not_a_traceback(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert ops.main(["spend-text", "alpine", "x", "1", "1"]) == 2
        assert ops.main(["nonsense"]) == 2
        assert ops.main([]) == 2
        assert "ops.py post" in capsys.readouterr().err
