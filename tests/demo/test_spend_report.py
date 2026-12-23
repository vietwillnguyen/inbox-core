"""deploy/demo/litellm/spend_report.py: the gateway's spend report, alerts and daily summary.

Everything but the database and Redis calls, which deploy/tests/spend_records_test.sh
runs against the real gateway.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import re
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
LITELLM = ROOT / "deploy" / "demo" / "litellm"
NOW = datetime(2026, 12, 15, 9, 30, tzinfo=UTC)


def _load(name: str = "spend_report") -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, LITELLM / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Its dataclasses look their module up while they are made.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


spend = _load()


def row(
    started: datetime = NOW,
    model_id: str = "assistant-gemini",
    status: str = "success",
    cost: float = 0.000025,
    tags: list[str] | None = None,
    fallbacks: str = "0",
) -> tuple[Any, ...]:
    if tags is None:
        tags = ["client:quillmoor", "channel:web_widget", "inbox:3", "purpose:triage"]
    return (started.replace(tzinfo=None), model_id, status, cost, json.dumps(tags), fallbacks)


def calls(*rows: tuple[Any, ...]) -> list[Any]:
    return [spend.call_from_row(r) for r in rows]


def test_the_window_key_is_the_spend_caps(monkeypatch: pytest.MonkeyPatch) -> None:
    custom_logger = ModuleType("litellm.integrations.custom_logger")
    custom_logger.CustomLogger = type("CustomLogger", (), {})  # type: ignore[attr-defined]
    redis_asyncio = ModuleType("redis.asyncio")
    redis_asyncio.Redis = type("Redis", (), {})  # type: ignore[attr-defined]
    for module in (
        ModuleType("litellm"),
        ModuleType("litellm.integrations"),
        custom_logger,
        ModuleType("redis"),
        redis_asyncio,
    ):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setitem(sys.modules, "spend_cap", ModuleType("spend_cap"))
    assert _load("spend_cap").KEY == spend.KEY


class TestRows:
    def test_a_zalo_conversations_spend_is_filed_under_zalo_not_other(self) -> None:
        tags = ["client:quillmoor", "channel:zalo", "inbox:3", "purpose:triage"]
        (call,) = calls(row(tags=tags))
        assert call.channel == "zalo"

    def test_a_row_names_its_route_channel_and_purpose(self) -> None:
        (call,) = calls(row())
        assert (call.route, call.channel, call.purpose) == ("gemini", "web_widget", "triage")
        assert call.started == NOW
        assert call.cost == pytest.approx(0.000025)
        assert not call.failed
        assert not call.fallback

    def test_a_success_after_a_fallback_is_a_fallback(self) -> None:
        (call,) = calls(row(model_id="assistant-openrouter", fallbacks="1"))
        assert call.route == "openrouter"
        assert call.fallback

    def test_a_failure_is_failed_and_never_a_fallback(self) -> None:
        (call,) = calls(row(status="failure", cost=0, fallbacks="1"))
        assert call.failed
        assert not call.fallback

    def test_a_call_refused_before_any_route_has_none(self) -> None:
        assert calls(row(model_id=""))[0].route == "none"

    def test_a_model_added_in_the_dashboard_is_named_by_its_id(self) -> None:
        assert calls(row(model_id="5f2c-model"))[0].route == "5f2c-model"

    def test_anything_but_plain_words_reads_as_other(self) -> None:
        (call,) = calls(
            row(
                model_id="assistant-<script> hello",
                tags=["channel:carrier-pigeon", "purpose:my bike was stolen"],
            )
        )
        assert (call.route, call.channel, call.purpose) == ("other", "other", "other")

    def test_untagged_and_unreadable_tags(self) -> None:
        (untagged,) = calls(row(tags=[]))
        assert (untagged.channel, untagged.purpose) == ("untagged", "untagged")
        broken = spend.call_from_row((NOW, "assistant-gemini", "success", 0, "{not json", "x"))
        assert (broken.channel, broken.fallback) == ("untagged", False)


class TestReport:
    def window(self, spent: float = 0.25) -> Any:
        return spend.Window(spent, 1.0, NOW + timedelta(hours=3))

    def test_today_and_the_last_seven_days_side_by_side(self) -> None:
        yesterday = NOW - timedelta(days=1)
        text = spend.report(
            calls(
                row(),
                row(tags=["channel:messenger", "purpose:answer"], cost=0.0001),
                row(model_id="assistant-openrouter", fallbacks="1", started=yesterday),
                row(status="failure", cost=0, started=yesterday),
            ),
            self.window(),
            NOW,
        )
        assert "0.2500 of 1.00 US dollars spent (25%) in the current window" in text
        assert "renews 2026-12-15 12:30 UTC" in text
        assert "Fallbacks to the next route: 0 today, 1 in the last 7 days." in text
        lines = {line.split("  ")[0]: line.split() for line in text.splitlines()}
        assert lines["all"][1:] == ["2", "0", "0.000125", "4", "1", "0.000150"]
        assert lines["route gemini"][2:] == ["2", "0", "0.000125", "3", "1", "0.000125"]
        assert lines["route openrouter"][2:] == ["0", "0", "0.000000", "1", "0", "0.000025"]
        assert lines["channel messenger"][2:] == ["1", "0", "0.000100", "1", "0", "0.000100"]
        assert lines["purpose triage"][2:] == ["1", "0", "0.000025", "3", "1", "0.000050"]

    def test_with_nothing_spent_and_no_calls(self) -> None:
        text = spend.report([], spend.Window(0.0, 1.0), NOW)
        assert "Nothing spent in the current window" in text
        assert "No model calls in the last 7 days." in text


class TestThresholds:
    @pytest.mark.parametrize(
        ("spent", "due"), [(0.49, []), (0.5, [50]), (0.79, [50]), (0.8, [50, 80]), (1.2, [50, 80])]
    )
    def test_the_thresholds_a_window_has_reached(self, spent: float, due: list[int]) -> None:
        window = spend.Window(spent, 1.0, NOW + timedelta(hours=1))
        assert spend.due_thresholds(window) == due

    def test_no_window_has_no_threshold(self) -> None:
        assert spend.due_thresholds(spend.Window(0.0, 1.0)) == []

    def test_the_alert_is_numbers_and_fixed_phrases(self) -> None:
        window = spend.Window(0.5123, 1.0, NOW + timedelta(hours=1))
        text = spend.threshold_message("Quillmoor Cycle Works", 50, window)
        headline = "Quillmoor Cycle Works: 50% of the daily model budget is spent"
        assert text.splitlines()[0] == headline
        assert "0.5123 of 1.00 US dollars spent (51%)" in text
        assert "renews 2026-12-15 10:30 UTC" in text


class TestSummary:
    def test_the_day_by_route_channel_and_purpose(self) -> None:
        day = calls(
            row(),
            row(tags=["channel:email", "purpose:answer"]),
            row(model_id="assistant-openrouter", fallbacks="1"),
            row(status="failure", cost=0),
        )
        text = spend.summary_message("Quillmoor", date(2026, 12, 14), day, spend.Window(0.0, 1.0))
        assert text.splitlines()[0] == "Quillmoor: model spend on 2026-12-14 (UTC)"
        assert "Calls 4 (1 failed, 1 fell back to the next route), cost 0.000075" in text
        assert "By route: gemini 3 (0.000050), openrouter 1 (0.000025)." in text
        assert "By channel: web_widget 3 (0.000050), email 1 (0.000025)." in text
        assert "By purpose: triage 3 (0.000050), answer 1 (0.000025)." in text
        assert "Now: Nothing spent in the current window" in text

    def test_a_day_without_calls(self) -> None:
        text = spend.summary_message("", date(2026, 12, 14), [], spend.Window(0.0, 1.0))
        assert text.startswith("inbox-core: model spend on 2026-12-14 (UTC)\nCalls 0 (")
        assert "By route" not in text

    def test_only_words_and_numbers_reach_the_message(self) -> None:
        secret = "my bike was stolen outside the cafe"
        day = calls(row(model_id=f"assistant-{secret}", tags=[f"channel:{secret}", secret]))
        text = spend.summary_message("Org", date(2026, 12, 14), day, spend.Window(0.0, 1.0))
        assert "stolen" not in text
        assert re.fullmatch(r"[A-Za-z0-9 :.,()%_\n-]+", text), text


class TestWebhook:
    @pytest.mark.parametrize(
        "url",
        [
            "https://discord.com/api/webhooks/123/abc_DEF-9",
            "https://discordapp.com/api/webhooks/123/abc",
            "https://ptb.discord.com/api/webhooks/123/abc",
            "https://canary.discord.com/api/webhooks/123/abc",
        ],
    )
    def test_a_discord_webhook_is_used_as_it_is(self, url: str) -> None:
        assert spend.discord_webhook(f" {url} ") == url

    def test_apprises_discord_form_is_read(self) -> None:
        assert (
            spend.discord_webhook("discord://123/abc") == "https://discord.com/api/webhooks/123/abc"
        )

    @pytest.mark.parametrize(
        "url",
        [
            "",
            "mailto://owner@example.com",
            "http://discord.com/api/webhooks/123/abc",
            "https://discord.com.example/api/webhooks/123/abc",
            "https://discord.com/api/webhooks/123/abc?wait=true&thread_id=evil",
        ],
    )
    def test_anything_else_is_not_used(self, url: str) -> None:
        assert spend.discord_webhook(url) is None

    def test_the_body_pings_no_one_and_fits_discord(self) -> None:
        body = json.loads(spend.discord_body("@everyone " + "x" * 3000))
        assert body["allowed_mentions"] == {"parse": []}
        assert len(body["content"]) == 1900


class FakeStore(spend.Store):  # type: ignore[misc,name-defined]
    def __init__(self, window: Any) -> None:
        self.current = window
        self.keys: dict[str, str] = {}
        self.expiries: dict[str, int | None] = {}

    def window(self, budget: float) -> Any:
        # The real store reads the spend and measures it against the budget it is asked for.
        return dataclasses.replace(self.current, budget=budget)

    def claim(self, key: str, *, value: str = "1", ms: int | None) -> bool:
        assert ms is None or ms > 0
        if key in self.keys:
            return False
        self.keys[key] = value
        self.expiries[key] = ms
        return True

    def release(self, key: str) -> None:
        self.keys.pop(key, None)

    def get(self, key: str) -> str | None:
        return self.keys.get(key)


class TestWatch:
    def watch(self, window: Any, *, fail: bool = False) -> tuple[Any, list[str]]:
        sent: list[str] = []

        def send(text: str) -> None:
            if fail:
                raise OSError("unreachable")
            sent.append(text)

        store = FakeStore(window)
        watcher = spend.Watch(store, 1.0, "Org", send, lambda day: [], log=lambda _: None)
        return watcher, sent

    def test_each_threshold_is_alerted_once_a_window(self) -> None:
        renews = NOW + timedelta(hours=5)
        watcher, sent = self.watch(spend.Window(0.55, 1.0, renews))
        watcher.step(NOW, 0)
        watcher.step(NOW, 60)
        headline = "Org: 50% of the daily model budget is spent"
        assert [text.splitlines()[0] for text in sent] == [headline]
        watcher.store.current = spend.Window(0.85, 1.0, renews)
        watcher.step(NOW, 120)
        watcher.step(NOW, 180)
        assert len(sent) == 2
        assert sent[1].startswith("Org: 80% of the daily model budget is spent")

    def test_both_thresholds_at_once_send_one_alert(self) -> None:
        watcher, sent = self.watch(spend.Window(0.9, 1.0, NOW + timedelta(hours=1)))
        watcher.step(NOW, 0)
        assert len(sent) == 1
        assert sent[0].startswith("Org: 80%")
        assert {f"{spend.ALERTED}50", f"{spend.ALERTED}80"} <= set(watcher.store.keys)

    def test_a_failed_send_gives_the_claim_back_and_waits_before_trying_again(self) -> None:
        watcher, _ = self.watch(spend.Window(0.6, 1.0, NOW + timedelta(hours=1)), fail=True)
        watcher.step(NOW, 0)
        assert f"{spend.ALERTED}50" not in watcher.store.keys
        assert watcher.resume_at == 60
        watcher.step(NOW, 30)
        assert watcher.failures == 1
        watcher.step(NOW, 60)
        assert watcher.failures == 2
        assert watcher.resume_at == 180

    def test_the_summary_starts_with_the_first_whole_day_and_comes_once_a_day(self) -> None:
        watcher, sent = self.watch(spend.Window(0.0, 1.0))
        watcher.step(NOW, 0)
        tomorrow = NOW + timedelta(days=1)
        watcher.step(tomorrow, 60)
        assert sent == []
        after = NOW + timedelta(days=2)
        watcher.step(after, 120)
        watcher.step(after + timedelta(hours=1), 180)
        assert [text.splitlines()[0] for text in sent] == ["Org: model spend on 2026-12-16 (UTC)"]

    def test_the_summary_start_never_expires_and_the_alerts_and_summaries_do(self) -> None:
        watcher, sent = self.watch(spend.Window(0.6, 1.0, NOW + timedelta(hours=1)))
        watcher.step(NOW, 0)
        watcher.step(NOW + timedelta(days=2), 60)
        assert len(sent) == 2
        expiries = watcher.store.expiries
        assert expiries[spend.SUMMARY_SINCE] is None
        assert expiries[f"{spend.ALERTED}50"] == 3600 * 1000
        assert expiries[f"{spend.SUMMARY}2026-12-16"] == spend.SUMMARY_KEEP_SECONDS * 1000

    def test_a_summary_that_cannot_be_read_is_tried_again(self) -> None:
        watcher, sent = self.watch(spend.Window(0.0, 1.0))
        watcher.store.keys[spend.SUMMARY_SINCE] = "2026-12-01"

        def broken(day: date) -> list[Any]:
            raise OSError("database down")

        watcher.calls_on = broken
        watcher.step(NOW, 0)
        assert f"{spend.SUMMARY}2026-12-14" not in watcher.store.keys
        watcher.calls_on = lambda day: []
        watcher.step(NOW, 60)
        assert len(sent) == 1


class TestSnapshot:
    """The figures the inbox-core console reads: names, counts and cost, never text."""

    def test_the_week_by_route_channel_and_purpose_and_the_route_that_answered(self) -> None:
        week = calls(
            row(NOW - timedelta(days=3), cost=0.5),
            row(NOW - timedelta(days=1), model_id="assistant-openrouter", cost=0.2, fallbacks="1"),
            row(
                NOW,
                model_id="assistant-gemini",
                status="failure",
                cost=0,
                tags=["client:quillmoor", "channel:messenger", "inbox:4", "purpose:answer"],
            ),
        )
        window = spend.Window(0.7, 1.0, NOW + timedelta(hours=5))
        data = spend.snapshot(week, window, NOW)
        assert data["answering"] == "openrouter"  # the failed call, though newest, answered no one
        assert data["budget"] == 1.0
        assert data["spent"] == 0.7
        assert data["today"] == {"calls": 1, "cost": 0.0}
        assert data["fallbacks_week"] == 1
        assert data["week"]["route"] == {
            "gemini": {"calls": 2, "failed": 1, "fallbacks": 0, "cost": 0.5},
            "openrouter": {"calls": 1, "failed": 0, "fallbacks": 1, "cost": 0.2},
        }
        assert set(data["week"]["channel"]) == {"web_widget", "messenger"}
        assert set(data["week"]["purpose"]) == {"triage", "answer"}

    def test_nothing_is_a_snapshot_that_names_no_route(self) -> None:
        data = spend.snapshot([], spend.Window(0.0, 1.0), NOW)
        assert data["answering"] == ""
        assert data["renews"] == ""
        assert data["week"] == {"route": {}, "channel": {}, "purpose": {}}

    def test_the_file_is_replaced_whole_and_leaves_no_partial_one(self, tmp_path: Path) -> None:
        path = tmp_path / "spend.json"
        spend.write_snapshot(str(path), {"a": 1})
        spend.write_snapshot(str(path), {"a": 2})
        assert json.loads(path.read_text(encoding="utf-8")) == {"a": 2}
        assert [p.name for p in tmp_path.iterdir()] == ["spend.json"]


class TestPerClient:
    """The hosted gateway's reports, alerts and monthly cost, one client at a time ."""

    def test_a_clients_window_and_claims_are_its_own(self) -> None:
        assert spend.window_key("alpine") == "inbox-core:spend:1d:alpine"
        assert spend.window_key("") == spend.KEY
        assert spend.scoped(spend.ALERTED, "alpine") == spend.ALERTED + "alpine:"
        assert spend.scoped(spend.ALERTED, "") == spend.ALERTED

    def test_a_row_names_the_client_its_tag_names(self) -> None:
        (call,) = calls(row(tags=["client:alpine", "purpose:answer"]))
        (bare,) = calls(row(tags=["purpose:answer"]))
        (odd,) = calls(row(tags=["client:Not A Client"]))

        assert (call.client, bare.client, odd.client) == ("alpine", "untagged", "other")

    def test_a_hosted_deployment_id_names_the_route(self) -> None:
        assert spend.route_name("assistant-alpine--g0003-0123456789ab-openrouter") == "openrouter"
        assert spend.route_name("assistant-alpine--g0003-0123456789ab-stand-in") == "stand-in"

    def test_two_clients_on_one_window_alert_by_their_own_budget_and_keep_their_own_claims(
        self,
    ) -> None:
        sent: dict[str, list[str]] = {"alpine": [], "bravo": []}
        window = spend.Window(0.55, 1.0, NOW + timedelta(hours=5))
        store = FakeStore(window)
        budgets = {"alpine": 1.0, "bravo": 0.6}
        watchers = {
            name: spend.Watch(
                store,
                budgets[name],
                name.title(),
                sent[name].append,
                lambda day: [],
                client=name,
                log=lambda _: None,
            )
            for name in sent
        }

        for watcher in watchers.values():
            watcher.step(NOW, 0)

        assert [text.splitlines()[0] for text in sent["alpine"]] == [
            "Alpine: 50% of the daily model budget is spent"
        ]
        assert [text.splitlines()[0] for text in sent["bravo"]] == [
            "Bravo: 80% of the daily model budget is spent"
        ]
        claims = {key for key in store.keys if key.startswith(spend.ALERTED)}
        assert claims == {
            f"{spend.ALERTED}alpine:50",
            f"{spend.ALERTED}bravo:50",
            f"{spend.ALERTED}bravo:80",
        }

    def test_the_month_before_is_sent_once_on_the_first_day_of_a_month(self) -> None:
        sent: list[str] = []
        asked: list[tuple[date, date]] = []

        def month(first: date, after: date) -> list[Any]:
            asked.append((first, after))
            return calls(row(cost=0.5), row(status="failure", cost=0.0))

        store = FakeStore(spend.Window(0.0, 1.0))
        store.keys[spend.scoped(spend.SUMMARY_SINCE, "alpine")] = "2026-10-20"
        watcher = spend.Watch(
            store,
            1.0,
            "Alpine",
            sent.append,
            lambda day: [],
            client="alpine",
            month_calls=month,
            log=lambda _: None,
        )
        first_of_month = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)

        watcher.step(first_of_month, 0)
        watcher.step(first_of_month + timedelta(hours=1), 60)

        assert asked == [(date(2026, 11, 1), date(2026, 12, 1))]
        monthly_texts = [text for text in sent if "model cost in" in text]
        assert monthly_texts == [
            "Alpine: model cost in 2026-11 (UTC)\n"
            "Calls 2 (1 failed, 0 fell back to the next route), cost 0.500000 US dollars."
        ]

    def test_no_monthly_cost_is_sent_for_a_month_before_the_watch_began(self) -> None:
        sent: list[str] = []
        store = FakeStore(spend.Window(0.0, 1.0))
        watcher = spend.Watch(
            store,
            1.0,
            "Alpine",
            sent.append,
            lambda day: [],
            client="alpine",
            month_calls=lambda first, after: calls(row()),
            log=lambda _: None,
        )

        watcher.step(datetime(2026, 12, 1, 8, 0, tzinfo=UTC), 0)

        assert sent == []

    def test_the_monthly_report_adds_each_client_up(self) -> None:
        report = spend.monthly_report(
            calls(
                row(cost=0.25, tags=["client:alpine"]),
                row(cost=0.25, tags=["client:alpine"], status="failure"),
                row(cost=1.0, tags=["client:bravo"]),
            ),
            date(2026, 12, 1),
        )

        lines = report.splitlines()
        assert lines[0] == "Model cost by client, 2026-12 (UTC)"
        assert lines[2].split() == ["alpine", "2", "1", "0", lines[2].split()[4]]
        assert float(lines[2].split()[4]) == pytest.approx(0.5)
        assert lines[3].split()[:4] == ["bravo", "1", "0", "0"]
        assert lines[4].split()[:4] == ["all", "3", "1", "0"]

    def test_a_month_is_read_as_year_and_month_only(self) -> None:
        assert spend.month_start("2026-11") == date(2026, 11, 1)
        with pytest.raises(ValueError, match="does not match"):
            spend.month_start("last month")

    def test_each_clients_budget_comes_from_spend_clients(self) -> None:
        env = {
            "SPEND_CLIENTS": json.dumps(
                [
                    {"name": "alpine", "organisation": "Alpine", "budget": 0.5, "alert_url": ""},
                    {"name": "bravo", "organisation": "Bravo", "budget": 2, "alert_url": ""},
                ]
            )
        }

        assert spend.client_budgets(env) == {"alpine": 0.5, "bravo": 2.0}
        assert spend.client_budgets({}) == {}

    @pytest.mark.parametrize(
        "entry", [{"name": "Bad Name", "budget": 1}, {"name": "alpine", "budget": 0}]
    )
    def test_an_entry_that_is_not_a_client_is_refused(self, entry: dict[str, Any]) -> None:
        with pytest.raises(ValueError, match="not a client"):
            spend.client_budgets({"SPEND_CLIENTS": json.dumps([entry])})


class _DeadlockError(Exception):
    sqlstate = "40P01"


class _RefusedError(Exception):
    sqlstate = "28P01"


def _ensure_after(monkeypatch: pytest.MonkeyPatch, failures: list[Exception]) -> list[int]:
    """Make ensure's one pass raise each of failures, then succeed; the passes it made."""
    passes: list[int] = []

    def once(*, scrub: bool) -> str:
        passes.append(1)
        if failures:
            raise failures.pop(0)
        return "records are metadata only: trigger added, 0 older rows scrubbed"

    monkeypatch.setattr(spend, "_ensure_once", once)
    monkeypatch.setattr(spend.time, "sleep", lambda _seconds: None)
    return passes


class TestEnsureDeadlock:
    """The gateway's start-up index build and ensure can deadlock on the records table."""

    def test_a_deadlock_is_asked_again_and_a_later_pass_answers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        passes = _ensure_after(monkeypatch, [_DeadlockError(), _DeadlockError()])
        assert spend.ensure() == "records are metadata only: trigger added, 0 older rows scrubbed"
        assert len(passes) == 3

    def test_a_deadlock_that_never_clears_is_raised_after_five_passes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        passes = _ensure_after(monkeypatch, [_DeadlockError() for _ in range(9)])
        with pytest.raises(_DeadlockError):
            spend.ensure()
        assert len(passes) == 5

    def test_any_other_failure_is_raised_at_once(self, monkeypatch: pytest.MonkeyPatch) -> None:
        passes = _ensure_after(monkeypatch, [_RefusedError()])
        with pytest.raises(_RefusedError):
            spend.ensure()
        assert len(passes) == 1
