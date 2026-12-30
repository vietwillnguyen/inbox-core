"""Settings changed while the service runs: versions, live swap, checks, endpoints.

Intent: the captain asked that an administrator can create, change and remove
every client.toml setting while the service runs, live in seconds with no
restart, as numbered versions validated whole, each recording who, when, a
note, its source and the changed key names; a publish names its base and a
stale one is refused with what changed; the classifier, handlers,
notifications and fallback delivery are rebuilt in place; each message reads
the live version so every worker catches up; a version that fails to build
changes nothing and alerts the operator; message content is never logged.
The captain then chose that the golden test cases be kept with each version, so
an administrator changes a category and its cases together and the optional
golden-set test runs the draft's own cases. Last, the captain asked that checks
grow with risk, "golden set before the assistant answers more": a publish or
restore that lets the assistant answer more waits until a golden-set run of
that draft passes, and one that widens nothing stays instant.
"""

from __future__ import annotations

import copy
import json
import logging
import threading
import tomllib
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, cast

import pytest

from inbox_core.alerts import OperatorAlerts
from inbox_core.chatwoot.service import CHANNEL
from inbox_core.config import ClientConfig, read_config_mapping
from inbox_core.delivery import InMemorySendCaps
from inbox_core.evals.golden import read_golden_cases
from inbox_core.examples.demo import EXAMPLE_DIR
from inbox_core.golden_runs import GoldenRuns
from inbox_core.settings_checks import CheckResult
from inbox_core.settings_versions import SqlAlchemySettingsVersions
from inbox_core.store.sqlalchemy import golden_runs
from tests.chatwoot.conftest import PUBLIC_ORIGIN, Stack, build_stack
from tests.chatwoot.fake import ADMIN_TOKEN, OTHER_AGENT_TOKEN
from tests.chatwoot.test_tab import bearer, session_of
from tests.test_notify import RECEIVED

HOURS = "What are your opening hours?"
JOIN = "How do I join the library as a member?"
CHATTY = "Zinnia-0417 unique words a visitor typed about the quarry gate"
SETTINGS = "/tab/assistant/settings"


GOLDEN_FILE = EXAMPLE_DIR / "golden.toml"
WITH_GOLDEN = {"INBOX_CORE_GOLDEN": str(GOLDEN_FILE)}
RESERVATION_CASES = [
    "reservation-en-cancel",
    "reservation-en-reserve",
    "reservation-es-change",
    "reservation-es-reserve",
]


def example() -> dict[str, Any]:
    return copy.deepcopy(dict(read_config_mapping(EXAMPLE_DIR / "client.toml")))


def golden() -> list[dict[str, Any]]:
    return cast("list[dict[str, Any]]", copy.deepcopy(list(read_golden_cases(GOLDEN_FILE))))


def moved() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """``reservation`` answered by the assistant, and its golden cases changed to match."""
    mapping = example()
    for category in mapping["triage"]["categories"]:
        if category["name"] == "reservation":
            category["auto_answer"] = True
    cases = golden()
    for case in cases:
        if case["expected_category"] == "reservation":
            case["expected_tier"] = "auto_answer"
            case["must_mention"] = ["another seven days"]
    return mapping, cases


def get(stack: Stack, path: str, token: str = ADMIN_TOKEN) -> Any:
    return stack.client.get(path, headers=bearer(session_of(stack, token)))


def post(
    stack: Stack,
    path: str,
    body: dict[str, Any],
    token: str = ADMIN_TOKEN,
    origin: str = PUBLIC_ORIGIN,
) -> Any:
    session = session_of(stack, token)
    return stack.client.post(
        path, json=body, headers={"Authorization": f"Bearer {session}", "Origin": origin}
    )


def publish(stack: Stack, mapping: dict[str, Any], base: int, note: str = "") -> Any:
    return post(stack, f"{SETTINGS}/publish", {"settings": mapping, "base": base, "note": note})


class Transport:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def notify_staff(self, title: str, body: str) -> None:
        self.sent.append((title, body))


def watch_alerts(stack: Stack) -> Transport:
    transport = Transport()
    store = stack.parts.store
    live = stack.parts.service._live
    assert live is not None
    live.use_alerts(
        OperatorAlerts(
            transport,
            organisation="Brambleford Tool Library",
            claim=store.claim_reminder,
            release=store.release_reminder,
        )
    )
    return transport


def when_golden_runs_end(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """An event set each time a background golden-set run records its end."""
    ended = threading.Event()
    original = GoldenRuns.finish

    def finish(self: GoldenRuns, run_id: str, result: Mapping[str, Any]) -> None:
        original(self, run_id, result)
        ended.set()

    monkeypatch.setattr(GoldenRuns, "finish", finish)
    return ended


def golden_passes(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Every golden-set test passes with a made-up result, in place of a model; and its end."""
    from inbox_core.chatwoot import live as live_module

    monkeypatch.setattr(
        live_module,
        "check_golden",
        lambda *_args: CheckResult("golden_set", "passed", "43 cases: made-up result."),
    )
    return when_golden_runs_end(monkeypatch)


def after_golden(stack: Stack, path: str, body: dict[str, Any], ended: threading.Event) -> Any:
    """Send a publish or restore that widens: held while its golden-set test runs, then again."""
    ended.clear()
    held = post(stack, path, body)
    assert held.status_code == 202, held.text
    assert ended.wait(timeout=10)
    return post(stack, path, body)


def runs_recorded(stack: Stack) -> int:
    """How many golden-set runs the service's database holds."""
    from sqlalchemy import func, select

    live = stack.parts.service._live
    assert live is not None
    assert live._golden_runs is not None
    with live._golden_runs._engine.connect() as connection:
        return int(connection.execute(select(func.count()).select_from(golden_runs)).scalar_one())


def lower_threshold() -> dict[str, Any]:
    """The example at a lower confidence: it answers more, and every golden case still fits."""
    wider = example()
    wider["triage"]["confidence_threshold"] = 0.4
    return wider


@pytest.fixture
def live(tmp_path: Path) -> Iterator[Stack]:
    stack = build_stack(tmp_path)
    yield stack
    stack.parts.store.close()


class TestStart:
    def test_the_mounted_file_is_version_one(self, live: Stack) -> None:
        view = get(live, SETTINGS).json()
        assert view["version"] == 1
        assert view["source"] == "file"
        assert view["settings"] == example()
        (only,) = get(live, f"{SETTINGS}/versions").json()["versions"]
        assert only["version"] == 1
        assert only["changed"] == []

    def test_a_settings_file_with_a_retired_setting_is_shown_as_the_person_it_means(
        self, tmp_path: Path
    ) -> None:
        client = tmp_path / "legacy-client.toml"
        text = (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
        assert "[delivery]\n" in text
        client.write_text(
            text.replace("[delivery]\n", '[delivery]\napproval_categories = ["faq"]\n', 1),
            encoding="utf-8",
        )
        stack = build_stack(tmp_path, env={"INBOX_CORE_CONFIG": str(client)})
        try:
            shown = get(stack, SETTINGS).json()["settings"]
            assert "approval_categories" not in shown["delivery"]
            faq = next(c for c in shown["triage"]["categories"] if c["name"] == "faq")
            assert not faq.get("auto_answer", False)
        finally:
            stack.parts.store.close()

    def test_a_restart_on_the_same_file_keeps_a_console_change(self, tmp_path: Path) -> None:
        first = build_stack(tmp_path)
        try:
            changed = example()
            changed["delivery"]["daily_send_cap"] = 12
            assert publish(first, changed, 1, "lower cap").status_code == 200
        finally:
            first.parts.store.close()
        second = build_stack(tmp_path)
        try:
            view = get(second, SETTINGS).json()
            assert view["version"] == 2
            assert view["source"] == "console"
            assert second.parts.service._config.delivery.daily_send_cap == 12
        finally:
            second.parts.store.close()

    def test_a_newer_file_becomes_a_new_version_on_the_next_start(self, tmp_path: Path) -> None:
        first = build_stack(tmp_path)
        first.parts.store.close()
        text = (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
        newer = tmp_path / "newer.toml"
        newer.write_text(text.replace("daily_send_cap = 40", "daily_send_cap = 25"))
        second = build_stack(tmp_path, env={"INBOX_CORE_CONFIG": str(newer)})
        try:
            view = get(second, SETTINGS).json()
            assert view["version"] == 2
            assert view["source"] == "file"
            versions = get(second, f"{SETTINGS}/versions").json()["versions"]
            assert versions[0]["changed"] == ["delivery.daily_send_cap"]
        finally:
            second.parts.store.close()

    def test_a_client_file_with_an_ordinary_slug_still_starts_and_is_version_one(
        self, tmp_path: Path
    ) -> None:
        text = (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
        slug = "see help-desk-frequently-asked-questions and ask-a-question-about-volunteering"
        path = tmp_path / "slugs.toml"
        path.write_text(text.replace("a made-up,", f"{slug}, a made-up,", 1), encoding="utf-8")
        stack = build_stack(tmp_path, env={"INBOX_CORE_CONFIG": str(path)})
        try:
            assert get(stack, SETTINGS).json()["version"] == 1
        finally:
            stack.parts.store.close()

    def test_a_comment_only_change_to_the_file_does_not_undo_a_console_change(
        self, tmp_path: Path
    ) -> None:
        first = build_stack(tmp_path)
        try:
            changed = example()
            changed["delivery"]["daily_send_cap"] = 12
            assert publish(first, changed, 1).status_code == 200
        finally:
            first.parts.store.close()
        text = (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
        commented = tmp_path / "commented.toml"
        commented.write_text("# a note added later\n" + text, encoding="utf-8")
        second = build_stack(tmp_path, env={"INBOX_CORE_CONFIG": str(commented)})
        try:
            assert get(second, SETTINGS).json()["version"] == 2
            assert second.parts.service._config.delivery.daily_send_cap == 12
        finally:
            second.parts.store.close()

    def test_a_newest_version_that_does_not_build_starts_on_the_newest_one_that_does(
        self, tmp_path: Path
    ) -> None:
        first = build_stack(tmp_path)
        try:
            versions = SqlAlchemySettingsVersions(first.parts.store._engine)
            good = example()
            good["delivery"]["daily_send_cap"] = 12
            versions.save(good, base=1, author="Dana", note="", source="console")
            invalid = example()
            invalid["triage"]["confidence_threshold"] = 7
            versions.save(invalid, base=2, author="Dana", note="", source="console")
            broken = example()
            broken["history"] = {"turns": 4}
            broken["delivery"]["daily_send_cap"] = 5
            versions.save(broken, base=3, author="Dana", note="", source="console")
        finally:
            first.parts.store.close()
        RECEIVED.clear()
        second = build_stack(tmp_path, env={"INBOX_CORE_ALERT_URL": "inboxcoretest://staff/"})
        try:
            (alert,) = RECEIVED
            assert (
                alert["title"] == "Brambleford Tool Library: settings version 4 could not be used"
            )
            assert "now runs version 2 instead" in alert["body"]
            view = get(second, SETTINGS).json()
            assert view["version"] == 2
            assert view["newest"] == 4
            assert second.parts.service._config.delivery.daily_send_cap == 12
            second.visitor_says(50, 750, JOIN)
            assert "Thank you for your interest" in " ".join(second.chatwoot.public_messages(50))
        finally:
            second.parts.store.close()

    def test_a_newest_version_that_no_longer_validates_is_skipped_with_an_alert(
        self, tmp_path: Path
    ) -> None:
        first = build_stack(tmp_path)
        try:
            invalid = example()
            invalid["triage"]["confidence_threshold"] = 7
            SqlAlchemySettingsVersions(first.parts.store._engine).save(
                invalid, base=1, author="Dana", note="", source="console"
            )
        finally:
            first.parts.store.close()
        RECEIVED.clear()
        second = build_stack(tmp_path, env={"INBOX_CORE_ALERT_URL": "inboxcoretest://staff/"})
        try:
            (alert,) = RECEIVED
            assert "settings version 2 could not be used" in alert["title"]
            assert "now runs version 1 instead" in alert["body"]
            assert get(second, SETTINGS).json()["version"] == 1
        finally:
            second.parts.store.close()

    def test_when_only_the_imported_file_version_builds_the_service_starts_on_it(
        self, tmp_path: Path
    ) -> None:
        first = build_stack(tmp_path)
        try:
            broken = example()
            broken["history"] = {"turns": 4}
            broken["delivery"]["daily_send_cap"] = 5
            SqlAlchemySettingsVersions(first.parts.store._engine).save(
                broken, base=1, author="Dana", note="", source="console"
            )
            versions = SqlAlchemySettingsVersions(first.parts.store._engine)
            assert versions.latest_number() == 2
        finally:
            first.parts.store.close()
        second = build_stack(tmp_path)
        try:
            assert get(second, SETTINGS).json()["version"] == 1
            assert second.parts.service._config.delivery.daily_send_cap == 40
        finally:
            second.parts.store.close()

    def test_the_holding_message_caps_follow_the_version_the_service_starts_on(
        self, tmp_path: Path
    ) -> None:
        first = build_stack(tmp_path)
        try:
            changed = example()
            changed["delivery"]["daily_send_cap"] = 1
            assert publish(first, changed, 1).status_code == 200
        finally:
            first.parts.store.close()
        second = build_stack(tmp_path)
        try:
            caps = second.parts.service._fallback.caps
            assert isinstance(caps, InMemorySendCaps)
            assert caps.daily_cap == 1
        finally:
            second.parts.store.close()


class TestPublishLive:
    def test_a_template_change_answers_the_very_next_message(self, live: Stack) -> None:
        live.visitor_says(30, 600, JOIN)
        assert "Membership is open to anyone aged 18" in " ".join(live.chatwoot.public_messages(30))
        changed = example()
        changed["templates"]["membership"]["en"] = "Membership is free this month."
        response = publish(live, changed, 1, "friendlier text")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["version"] == 2
        assert body["running"] is True
        assert body["changed"] == ["templates.membership.en"]
        live.visitor_says(31, 601, JOIN)
        assert "Membership is free this month." in " ".join(live.chatwoot.public_messages(31))

    def test_a_delivery_mode_change_takes_effect_with_no_restart(self, tmp_path: Path) -> None:
        text = (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
        automatic = tmp_path / "automatic.toml"
        automatic.write_text(text.replace('mode = "draft"', 'mode = "auto"', 1), encoding="utf-8")
        stack = build_stack(tmp_path, mode="", env={"INBOX_CORE_CONFIG": str(automatic)})
        try:
            stack.visitor_says(32, 602, HOURS)
            assert len(stack.chatwoot.public_messages(32)) == 1
            changed = copy.deepcopy(dict(read_config_mapping(automatic)))
            changed["delivery"]["mode"] = "off"
            assert publish(stack, changed, 1, "stop sending").status_code == 200
            stack.visitor_says(33, 603, HOURS)
            assert stack.chatwoot.public_messages(33) == []
            assert len(stack.chatwoot.public_messages(32)) == 1
        finally:
            stack.parts.store.close()

    def test_the_hosts_mode_override_is_shown_beside_the_version_and_survives_a_publish(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # set-mode and hosting.toml [modes] stay the host's override, over every version.
        stack = build_stack(
            tmp_path,
            mode="draft",
            env={"INBOX_CORE_MODE_CHANNELS": "email=off", "INBOX_CORE_MODE_INBOXES": "7=auto"},
        )
        try:
            wanted = {"mode": "draft", "channels": {"email": "off"}, "inboxes": {"7": "auto"}}
            assert get(stack, SETTINGS).json()["overrides"] == wanted
            changed = example()
            changed["delivery"]["mode"] = "auto"
            body = {"settings": changed, "base": 1, "note": "more automatic"}
            published = after_golden(stack, f"{SETTINGS}/publish", body, golden_passes(monkeypatch))
            assert published.status_code == 200
            view = get(stack, SETTINGS).json()
            assert view["version"] == 2
            assert view["overrides"] == wanted
            stack.visitor_says(34, 604, HOURS)
            assert stack.chatwoot.public_messages(34) == []
        finally:
            stack.parts.store.close()

    def test_no_host_override_shows_none(self, tmp_path: Path) -> None:
        stack = build_stack(tmp_path, mode="")
        try:
            assert get(stack, SETTINGS).json()["overrides"] == {}
        finally:
            stack.parts.store.close()

    def test_a_category_can_be_removed_and_the_assistant_stops_answering_it(
        self, live: Stack
    ) -> None:
        changed = example()
        for category in changed["triage"]["categories"]:
            if category["name"] == "membership":
                category["auto_answer"] = False
        del changed["templates"]
        assert publish(live, changed, 1, "send membership to a person").status_code == 200
        live.visitor_says(34, 604, JOIN)
        assert live.audit.records[-1].tier != "auto_answer"
        assert live.audit.records[-1].decision == "handed_off"

    def test_the_store_and_its_conversations_are_kept_across_a_swap(self, live: Stack) -> None:
        live.visitor_says(35, 605, HOURS)
        (answer,) = live.chatwoot.public_messages(35)
        store, pipeline = live.parts.store, live.parts.pipeline
        changed = example()
        changed["organisation"]["summary"] = "a made-up lending library"
        assert publish(live, changed, 1).status_code == 200
        assert live.parts.pipeline is pipeline
        assert live.parts.store is store
        assert pipeline.config.organisation.summary == "a made-up lending library"
        assert store.find_conversation(CHANNEL, "35") is not None
        live.visitor_says(35, 606, HOURS)
        assert live.chatwoot.public_messages(35)[0] == answer

    def test_a_publish_from_a_stale_base_is_refused_with_what_changed(self, live: Stack) -> None:
        first = example()
        first["delivery"]["daily_send_cap"] = 12
        assert publish(live, first, 1).status_code == 200
        second = example()
        second["agent"] = {"name": "Bram"}
        response = publish(live, second, 1)
        assert response.status_code == 409
        assert response.json()["changed"] == ["delivery.daily_send_cap"]
        assert response.json()["current"] == 2
        assert get(live, SETTINGS).json()["version"] == 2

    def test_an_invalid_draft_saves_nothing_and_names_the_problems(self, live: Stack) -> None:
        bad = example()
        bad["triage"]["confidence_threshold"] = 9
        response = publish(live, bad, 1)
        assert response.status_code == 422
        assert response.json()["checks"][0]["status"] == "failed"
        assert get(live, SETTINGS).json()["version"] == 1

    def test_a_secret_is_refused_and_never_echoed(self, live: Stack) -> None:
        bad = example()
        bad["notifications"] = {"api_key": "plain-text-key-value"}
        response = publish(live, bad, 1)
        assert response.status_code == 422
        assert "plain-text-key-value" not in response.text
        assert get(live, f"{SETTINGS}/versions").json()["versions"][0]["version"] == 1

    def test_a_widening_change_with_no_golden_set_is_never_published(
        self, live: Stack, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ended = when_golden_runs_end(monkeypatch)
        held = publish(live, lower_threshold(), 1)
        assert held.status_code == 202
        assert ended.wait(timeout=10)
        run = get(live, f"{SETTINGS}/golden/{held.json()['golden_run']['id']}").json()
        assert run["check"]["status"] == "failed"
        assert "no golden set" in run["check"]["detail"]
        ended.clear()
        again = publish(live, lower_threshold(), 1)
        assert again.status_code == 202
        assert again.json()["golden_run"]["id"] != run["id"]
        assert ended.wait(timeout=10)
        assert get(live, SETTINGS).json()["version"] == 1

    def test_a_check_that_asks_for_the_golden_set_runs_it_in_the_background(
        self, live: Stack, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ended = when_golden_runs_end(monkeypatch)
        wider = example()
        wider["triage"]["confidence_threshold"] = 0.4
        plain = post(live, f"{SETTINGS}/check", {"settings": wider}).json()
        assert plain["golden_required"] is True
        assert plain.get("golden_run") is None
        assert next(c for c in plain["checks"] if c["name"] == "golden_set")["status"] == "skipped"
        asked = post(live, f"{SETTINGS}/check", {"settings": wider, "golden": True})
        assert asked.status_code == 200
        started = asked.json()["golden_run"]
        assert started["status"] == "running"
        assert started["digest"] == asked.json()["digest"] == plain["digest"]
        assert [c["name"] for c in asked.json()["checks"]] == [
            "code",
            "known_questions",
            "quick_replies",
        ]
        assert ended.wait(timeout=10)
        done = get(live, f"{SETTINGS}/golden/{started['id']}").json()
        assert done["status"] == "done"
        assert done["check"]["name"] == "golden_set"
        assert done["check"]["status"] == "failed"
        assert "no golden set" in done["check"]["detail"]

    def test_the_check_returns_while_the_golden_test_is_still_running_and_allows_one_at_a_time(
        self, live: Stack, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from inbox_core.chatwoot import live as live_module
        from inbox_core.settings_checks import CheckResult

        ended = when_golden_runs_end(monkeypatch)
        release = threading.Event()

        def slow(*_args: Any) -> CheckResult:
            release.wait(timeout=10)
            return CheckResult("golden_set", "passed", "43 cases: made-up result.")

        monkeypatch.setattr(live_module, "check_golden", slow)
        draft = example()
        first = post(live, f"{SETTINGS}/check", {"settings": draft, "golden": True})
        assert first.status_code == 200
        started = first.json()["golden_run"]
        assert started["status"] == "running"
        assert get(live, f"{SETTINGS}/golden/{started['id']}").json() == started
        second = post(live, f"{SETTINGS}/check", {"settings": draft, "golden": True})
        assert second.status_code == 409
        running = second.json()["golden_run"]
        assert (running["id"], running["digest"], running["started_at"]) == (
            started["id"],
            started["digest"],
            started["started_at"],
        )
        assert second.json()["passed"] is True
        assert [c["name"] for c in second.json()["checks"]][:2] == ["code", "known_questions"]
        edited = example()
        edited["triage"]["confidence_threshold"] = 0.4
        other = post(live, f"{SETTINGS}/check", {"settings": edited, "golden": True})
        assert other.status_code == 409
        assert other.json()["digest"] != other.json()["golden_run"]["digest"]
        release.set()
        assert ended.wait(timeout=10)
        done = get(live, f"{SETTINGS}/golden/{started['id']}").json()
        assert done["status"] == "done"
        assert done["check"]["status"] == "passed"
        ended.clear()
        third = post(live, f"{SETTINGS}/check", {"settings": draft, "golden": True})
        assert third.status_code == 200
        assert ended.wait(timeout=10)

    def test_another_worker_answers_the_poll_for_a_run_it_did_not_start(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ended = when_golden_runs_end(monkeypatch)
        a = build_stack(tmp_path)
        b = build_stack(tmp_path)
        try:
            started = post(a, f"{SETTINGS}/check", {"settings": example(), "golden": True}).json()
            assert ended.wait(timeout=10)
            seen = get(b, f"{SETTINGS}/golden/{started['golden_run']['id']}").json()
            assert seen["status"] == "done"
            assert seen["check"]["name"] == "golden_set"
        finally:
            a.parts.store.close()
            b.parts.store.close()

    def test_a_draft_that_fails_its_code_checks_starts_no_golden_test(self, live: Stack) -> None:
        bad = example()
        bad["nonsense"] = 1
        response = post(live, f"{SETTINGS}/check", {"settings": bad, "golden": True})
        assert response.status_code == 200
        assert response.json().get("golden_run") is None

    def test_an_unknown_golden_run_is_not_found_and_only_an_administrator_reads_one(
        self, live: Stack
    ) -> None:
        assert get(live, f"{SETTINGS}/golden/nosuchrun").status_code == 404
        other = get(live, f"{SETTINGS}/golden/nosuchrun", OTHER_AGENT_TOKEN)
        assert other.status_code == 403


class TestGoldenSetBeforeAnsweringMore:
    def test_a_widening_publish_waits_for_a_passing_golden_set_and_then_goes_live(
        self, live: Stack, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from inbox_core.chatwoot import live as live_module

        ended = when_golden_runs_end(monkeypatch)
        release = threading.Event()

        def gated(*_args: Any) -> CheckResult:
            release.wait(timeout=10)
            return CheckResult("golden_set", "passed", "43 cases: made-up result.")

        monkeypatch.setattr(live_module, "check_golden", gated)
        held = publish(live, lower_threshold(), 1, "answer at a lower confidence")
        assert held.status_code == 202, held.text
        body = held.json()
        assert body["held"] is True
        assert body["golden_run"]["status"] == "running"
        assert body["report"]["widened"] == ["triage.confidence_threshold"]
        assert body["report"]["golden_required"] is True
        assert get(live, SETTINGS).json()["version"] == 1
        assert live.parts.pipeline.config.triage.confidence_threshold != 0.4
        again = publish(live, lower_threshold(), 1, "answer at a lower confidence")
        assert again.status_code == 202
        assert again.json()["golden_run"]["id"] == body["golden_run"]["id"]
        release.set()
        assert ended.wait(timeout=10)
        done = publish(live, lower_threshold(), 1, "answer at a lower confidence")
        assert done.status_code == 200, done.text
        assert done.json()["version"] == 2
        assert live.parts.pipeline.config.triage.confidence_threshold == 0.4
        assert runs_recorded(live) == 1

    def test_a_widening_publish_whose_golden_set_fails_is_never_saved(
        self, live: Stack, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from inbox_core.chatwoot import live as live_module

        ended = when_golden_runs_end(monkeypatch)
        monkeypatch.setattr(
            live_module,
            "check_golden",
            lambda *_args: CheckResult(
                "golden_set", "failed", "43 cases: made-up result.", ("executive recall 90.0%",)
            ),
        )
        held = publish(live, lower_threshold(), 1)
        assert held.status_code == 202
        assert ended.wait(timeout=10)
        ended.clear()
        again = publish(live, lower_threshold(), 1)
        assert again.status_code == 202
        assert again.json()["golden_run"]["id"] != held.json()["golden_run"]["id"]
        assert ended.wait(timeout=10)
        assert [v["version"] for v in get(live, f"{SETTINGS}/versions").json()["versions"]] == [1]

    def test_a_publish_that_widens_nothing_is_instant_and_starts_no_golden_run(
        self, live: Stack
    ) -> None:
        narrower = example()
        narrower["delivery"]["daily_send_cap"] = 12
        response = publish(live, narrower, 1)
        assert response.status_code == 200
        assert response.json()["report"]["golden_required"] is False
        assert get(live, SETTINGS).json()["version"] == 2
        assert runs_recorded(live) == 0

    def test_a_pass_lets_only_the_draft_it_tested_go_live(
        self, live: Stack, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ended = golden_passes(monkeypatch)
        tested = lower_threshold()
        cases = get(live, SETTINGS).json()["golden_cases"]
        checked = post(
            live, f"{SETTINGS}/check", {"settings": tested, "golden": True, "golden_cases": cases}
        )
        assert checked.json()["golden_run"]["status"] == "running"
        assert ended.wait(timeout=10)
        other = lower_threshold()
        other["triage"]["confidence_threshold"] = 0.3
        ended.clear()
        untested = publish(live, other, 1)
        assert untested.status_code == 202
        assert ended.wait(timeout=10)
        assert get(live, SETTINGS).json()["version"] == 1
        # The check's pass is for the tested draft, with no second run.
        assert publish(live, tested, 1).status_code == 200
        assert runs_recorded(live) == 2
        assert live.parts.pipeline.config.triage.confidence_threshold == 0.4

    def test_a_publish_joins_its_drafts_running_test_and_another_draft_is_told_which_runs(
        self, live: Stack, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from inbox_core.chatwoot import live as live_module

        ended = when_golden_runs_end(monkeypatch)
        release = threading.Event()

        def gated(*_args: Any) -> CheckResult:
            release.wait(timeout=10)
            return CheckResult("golden_set", "passed", "43 cases: made-up result.")

        monkeypatch.setattr(live_module, "check_golden", gated)
        draft = lower_threshold()
        started = post(live, f"{SETTINGS}/check", {"settings": draft, "golden": True}).json()
        run_id = started["golden_run"]["id"]
        joined = publish(live, draft, 1)
        assert joined.status_code == 202
        assert joined.json()["golden_run"]["id"] == run_id
        other = example()
        other["delivery"]["daily_send_cap"] = 80
        refused = publish(live, other, 1)
        assert refused.status_code == 409
        assert refused.json()["golden_run"]["id"] == run_id
        assert refused.json()["widened"] == ["delivery.daily_send_cap"]
        release.set()
        assert ended.wait(timeout=10)
        assert publish(live, draft, 1).status_code == 200
        assert runs_recorded(live) == 1

    def test_without_a_judge_a_widening_publish_never_goes_live(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The example's stand-in classifier has no judge, so the real golden-set run fails.
        ended = when_golden_runs_end(monkeypatch)
        stack = build_stack(tmp_path, env=WITH_GOLDEN)
        try:
            mapping, cases = moved()
            body = {"settings": mapping, "golden_cases": cases, "base": 1}
            held = post(stack, f"{SETTINGS}/publish", body)
            assert held.status_code == 202
            assert ended.wait(timeout=10)
            run = get(stack, f"{SETTINGS}/golden/{held.json()['golden_run']['id']}").json()
            assert run["check"]["detail"] == "This service has no judge to score answers."
            assert get(stack, SETTINGS).json()["version"] == 1
        finally:
            stack.parts.store.close()


class TestGoldenCasesWithTheSettings:
    @pytest.fixture
    def golden_live(self, tmp_path: Path) -> Iterator[Stack]:
        stack = build_stack(tmp_path, env=WITH_GOLDEN)
        yield stack
        stack.parts.store.close()

    def test_the_golden_set_file_comes_in_with_version_one(self, golden_live: Stack) -> None:
        view = get(golden_live, SETTINGS).json()
        assert (view["version"], view["golden_set"]) == (1, True)
        assert view["golden_cases"] == golden()
        assert get(golden_live, f"{SETTINGS}/versions/1").json()["golden_cases"] == golden()

    def test_a_check_names_the_cases_a_moved_category_leaves_behind(
        self, golden_live: Stack
    ) -> None:
        mapping, _ = moved()
        report = post(golden_live, f"{SETTINGS}/check", {"settings": mapping}).json()
        assert report["passed"] is True
        fit = report["golden_fit"]
        assert fit["fits"] is False
        left = [case for case in fit["cases"] if case["problems"]]
        assert sorted(case["id"] for case in left) == RESERVATION_CASES
        assert {case["tier"] for case in left} == {"auto_answer"}

    def test_a_category_and_its_cases_are_published_as_one_version(
        self, golden_live: Stack, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mapping, cases = moved()
        checked = post(
            golden_live, f"{SETTINGS}/check", {"settings": mapping, "golden_cases": cases}
        ).json()
        assert checked["golden_fit"]["fits"] is True
        response = after_golden(
            golden_live,
            f"{SETTINGS}/publish",
            {"settings": mapping, "golden_cases": cases, "base": 1, "note": "reservations"},
            golden_passes(monkeypatch),
        )
        assert response.status_code == 200, response.text
        assert response.json()["changed"] == [
            *(f"golden.cases[{name}]" for name in RESERVATION_CASES),
            "triage.categories[reservation].auto_answer",
        ]
        view = get(golden_live, SETTINGS).json()
        assert view["version"] == 2
        assert view["golden_cases"] == cases
        assert "reservation" in golden_live.parts.service._config.triage.auto_answer_categories

    def test_the_golden_test_runs_the_drafts_cases_not_the_running_ones(
        self, golden_live: Stack, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ended = when_golden_runs_end(monkeypatch)
        mapping, cases = moved()

        def golden_test(body: dict[str, Any]) -> tuple[str, dict[str, Any]]:
            """The check's digest and the background run's result."""
            ended.clear()
            report = post(golden_live, f"{SETTINGS}/check", {**body, "golden": True}).json()
            run = report["golden_run"]
            assert run["digest"] == report["digest"]
            assert ended.wait(timeout=10)
            done = get(golden_live, f"{SETTINGS}/golden/{run['id']}").json()
            return report["digest"], cast("dict[str, Any]", done["check"])

        plain_digest, plain = golden_test({"settings": mapping})
        assert plain["detail"] == "The golden set does not fit the draft."
        # The example's stand-in classifier has no judge: past that the test needs a model.
        cases_digest, scored = golden_test({"settings": mapping, "golden_cases": cases})
        assert scored["detail"] == "This service has no judge to score answers."
        # The same settings with other cases are another draft under test.
        assert cases_digest != plain_digest

    def test_a_publish_that_names_no_cases_keeps_them(self, golden_live: Stack) -> None:
        changed = example()
        changed["delivery"]["daily_send_cap"] = 12
        assert publish(golden_live, changed, 1).status_code == 200
        assert get(golden_live, SETTINGS).json()["golden_cases"] == golden()

    def test_a_restore_brings_back_the_versions_cases(
        self, golden_live: Stack, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mapping, cases = moved()
        body = {"settings": mapping, "golden_cases": cases, "base": 1}
        ended = golden_passes(monkeypatch)
        assert after_golden(golden_live, f"{SETTINGS}/publish", body, ended).status_code == 200
        response = post(golden_live, f"{SETTINGS}/restore", {"version": 1, "base": 2})
        assert response.status_code == 200, response.text
        view = get(golden_live, SETTINGS).json()
        assert (view["version"], view["settings"], view["golden_cases"]) == (
            3,
            example(),
            golden(),
        )

    def test_a_restart_with_the_same_golden_file_keeps_the_consoles_cases(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        first = build_stack(tmp_path, env=WITH_GOLDEN)
        try:
            mapping, cases = moved()
            body = {"settings": mapping, "golden_cases": cases, "base": 1}
            ended = golden_passes(monkeypatch)
            assert after_golden(first, f"{SETTINGS}/publish", body, ended).status_code == 200
        finally:
            first.parts.store.close()
        second = build_stack(tmp_path, env=WITH_GOLDEN)
        try:
            view = get(second, SETTINGS).json()
            assert (view["version"], view["golden_cases"]) == (2, cases)
        finally:
            second.parts.store.close()

    def test_a_newer_golden_file_is_a_new_version_on_the_next_start(self, tmp_path: Path) -> None:
        first = build_stack(tmp_path, env=WITH_GOLDEN)
        first.parts.store.close()
        text = GOLDEN_FILE.read_text(encoding="utf-8")
        newer = tmp_path / "golden.toml"
        newer.write_text(text.replace("seven days", "ten days"), encoding="utf-8")
        second = build_stack(tmp_path, env={"INBOX_CORE_GOLDEN": str(newer)})
        try:
            view = get(second, SETTINGS).json()
            assert (view["version"], view["source"], view["note"]) == (
                2,
                "file",
                "a newer golden set file",
            )
            (loan,) = [case for case in view["golden_cases"] if case["id"] == "faq-en-loan"]
            assert loan["must_mention"] == ["ten days"]
        finally:
            second.parts.store.close()

    def test_an_unreadable_golden_file_is_logged_by_type_and_the_service_starts(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        broken = tmp_path / "golden.toml"
        broken.write_text('[[cases]]\nid = "Quarry-0417 unclosed\n', encoding="utf-8")
        with caplog.at_level(logging.WARNING):
            stack = build_stack(tmp_path, env={"INBOX_CORE_GOLDEN": str(broken)})
        try:
            view = get(stack, SETTINGS).json()
            assert (view["version"], view["golden_cases"]) == (1, [])
            assert "the golden set file was not imported (TOMLDecodeError)" in caplog.text
            assert "Quarry" not in caplog.text
        finally:
            stack.parts.store.close()

    def test_no_case_text_is_logged_through_an_import_a_check_and_a_publish(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mapping, cases = moved()
        cases[0]["text"] = CHATTY
        ended = when_golden_runs_end(monkeypatch)
        with caplog.at_level(logging.DEBUG):
            stack = build_stack(tmp_path, env=WITH_GOLDEN)
            try:
                body = {"settings": mapping, "golden_cases": cases}
                post(stack, f"{SETTINGS}/check", {**body, "golden": True})
                assert ended.wait(timeout=10)
                passing = golden_passes(monkeypatch)
                published = after_golden(stack, f"{SETTINGS}/publish", {**body, "base": 1}, passing)
                assert published.status_code == 200
            finally:
                stack.parts.store.close()
        assert "Zinnia" not in caplog.text
        assert "quarry" not in caplog.text


class TestEveryWorkerCatchesUp:
    def test_a_second_worker_runs_the_published_version_with_its_next_message(
        self, tmp_path: Path
    ) -> None:
        a = build_stack(tmp_path)
        b = build_stack(tmp_path)
        try:
            changed = example()
            changed["templates"]["membership"]["en"] = "Join at the desk, it costs nothing."
            assert publish(a, changed, 1).status_code == 200
            assert b.parts.pipeline.config.templates["membership"]["en"].startswith("Thank you")
            b.visitor_says(40, 700, JOIN)
            assert "Join at the desk" in " ".join(b.chatwoot.public_messages(40))
            assert get(b, SETTINGS).json()["version"] == 2
        finally:
            a.parts.store.close()
            b.parts.store.close()

    def test_a_version_that_cannot_be_built_changes_nothing_and_tells_the_operator_once(
        self, tmp_path: Path
    ) -> None:
        a = build_stack(tmp_path)
        b = build_stack(tmp_path)
        try:
            alerts = watch_alerts(b)
            # History needs a token this service does not have: it validates, it does not build.
            broken = example()
            broken["history"] = {"turns": 4}
            versions = SqlAlchemySettingsVersions(a.parts.store._engine)
            versions.save(broken, base=1, author="Dana", note="", source="console")
            b.visitor_says(41, 701, JOIN)
            b.visitor_says(42, 702, JOIN)
            assert b.parts.pipeline.config.history.enabled is False
            assert "Thank you for your interest" in " ".join(b.chatwoot.public_messages(41))
            assert [title for title, _ in alerts.sent] == [
                "Brambleford Tool Library: settings version 2 could not be built"
            ]
            assert "still running on version 1" in alerts.sent[0][1]
            assert get(b, SETTINGS).json()["version"] == 1
        finally:
            a.parts.store.close()
            b.parts.store.close()

    def test_a_newer_version_after_a_broken_one_is_picked_up(self, tmp_path: Path) -> None:
        a = build_stack(tmp_path)
        try:
            watch_alerts(a)
            versions = SqlAlchemySettingsVersions(a.parts.store._engine)
            broken = example()
            broken["history"] = {"turns": 4}
            versions.save(broken, base=1, author="Dana", note="", source="console")
            a.visitor_says(43, 703, JOIN)
            fixed = example()
            fixed["delivery"]["daily_send_cap"] = 12
            assert publish(a, fixed, 1).status_code == 409
            assert publish(a, fixed, 2).status_code == 200
            assert get(a, SETTINGS).json()["version"] == 3
        finally:
            a.parts.store.close()


class TestRestoreAndExport:
    def test_restoring_an_earlier_version_is_a_new_version_with_the_old_settings(
        self, live: Stack
    ) -> None:
        changed = example()
        changed["organisation"]["summary"] = "a made-up lending library"
        assert publish(live, changed, 1).status_code == 200
        response = post(live, f"{SETTINGS}/restore", {"version": 1, "base": 2})
        assert response.status_code == 200, response.text
        assert response.json()["version"] == 3
        assert response.json()["source"] == "restore"
        assert response.json()["changed"] == ["organisation.summary"]
        assert get(live, SETTINGS).json()["settings"] == example()
        assert (
            live.parts.service._config.organisation.summary == example()["organisation"]["summary"]
        )

    def test_a_restore_that_lets_the_assistant_answer_more_waits_for_the_golden_set(
        self, live: Stack, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        narrow = example()
        narrow["delivery"]["daily_send_cap"] = 12
        assert publish(live, narrow, 1).status_code == 200
        ended = golden_passes(monkeypatch)
        restore = {"version": 1, "base": 2}
        held = post(live, f"{SETTINGS}/restore", restore)
        assert held.status_code == 202
        assert held.json()["report"]["widened"] == ["delivery.daily_send_cap"]
        assert get(live, SETTINGS).json()["version"] == 2
        assert ended.wait(timeout=10)
        response = post(live, f"{SETTINGS}/restore", restore)
        assert response.status_code == 200
        assert get(live, SETTINGS).json()["version"] == 3

    def test_a_restore_that_widens_nothing_is_instant(self, live: Stack) -> None:
        changed = example()
        changed["organisation"]["summary"] = "a made-up lending library"
        assert publish(live, changed, 1).status_code == 200
        response = post(live, f"{SETTINGS}/restore", {"version": 1, "base": 2})
        assert response.status_code == 200
        assert runs_recorded(live) == 0

    def test_restoring_from_a_stale_base_or_a_missing_version_is_refused(self, live: Stack) -> None:
        changed = example()
        changed["organisation"]["summary"] = "a made-up lending library"
        publish(live, changed, 1)
        assert post(live, f"{SETTINGS}/restore", {"version": 1, "base": 1}).status_code == 409
        assert post(live, f"{SETTINGS}/restore", {"version": 9, "base": 2}).status_code == 404

    def test_a_version_exports_as_toml_that_reads_back_the_same(self, live: Stack) -> None:
        response = get(live, f"{SETTINGS}/versions/1/export")
        assert response.status_code == 200
        assert "attachment" in response.headers["content-disposition"]
        assert tomllib.loads(response.text) == example()
        assert ClientConfig.from_mapping(tomllib.loads(response.text))
        assert get(live, f"{SETTINGS}/versions/9/export").status_code == 404

    def test_one_version_is_read_with_its_settings(self, live: Stack) -> None:
        one = get(live, f"{SETTINGS}/versions/1").json()
        assert one["settings"] == example()
        assert one["source"] == "file"


class TestCheckAndTry:
    def test_a_check_saves_nothing(self, live: Stack) -> None:
        draft = example()
        draft["delivery"]["daily_send_cap"] = 12
        response = post(live, f"{SETTINGS}/check", {"settings": draft})
        assert response.status_code == 200
        assert response.json()["passed"] is True
        assert get(live, SETTINGS).json()["version"] == 1

    def test_a_message_tried_on_a_draft_uses_the_draft_and_not_the_live_settings(
        self, live: Stack
    ) -> None:
        draft = example()
        draft["templates"]["membership"]["en"] = "Draft words for joining."
        response = post(live, f"{SETTINGS}/try", {"settings": draft, "text": JOIN})
        assert response.status_code == 200, response.text
        assert response.json()["reply"] == "Draft words for joining."
        live_reply = post(live, "/tab/assistant/try", {"text": JOIN}).json()["reply"]
        assert live_reply.startswith("Thank you for your interest")
        assert get(live, SETTINGS).json()["version"] == 1

    def test_a_draft_that_does_not_validate_cannot_be_tried(self, live: Stack) -> None:
        draft = example()
        draft["nonsense"] = 1
        response = post(live, f"{SETTINGS}/try", {"settings": draft, "text": JOIN})
        assert response.status_code == 422
        assert response.json()["checks"][0]["status"] == "failed"


class TestWho:
    def test_only_an_administrator_from_the_tab_origin_may_read_or_change(
        self, live: Stack
    ) -> None:
        other = session_of(live, OTHER_AGENT_TOKEN)
        assert live.client.get(SETTINGS, headers=bearer(other)).status_code == 403
        assert live.client.get(SETTINGS).status_code == 401
        body = {"settings": example(), "base": 1}
        for path in ("publish", "check"):
            assert (
                post(live, f"{SETTINGS}/{path}", body, token=OTHER_AGENT_TOKEN).status_code == 403
            )
            assert (
                post(live, f"{SETTINGS}/{path}", body, origin="https://other.example").status_code
                == 403
            )
        assert get(live, SETTINGS).json()["version"] == 1

    def test_the_author_of_a_version_is_the_signed_in_administrator(self, live: Stack) -> None:
        changed = example()
        changed["delivery"]["daily_send_cap"] = 12
        publish(live, changed, 1, "a note")
        newest = get(live, f"{SETTINGS}/versions").json()["versions"][0]
        assert newest["author"]
        assert newest["note"] == "a note"
        assert newest["source"] == "console"


class TestNoMessageText:
    def test_a_message_is_in_no_log_through_a_publish_a_trial_and_a_failed_build(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        stack = build_stack(tmp_path)
        try:
            watch_alerts(stack)
            with caplog.at_level(logging.DEBUG):
                stack.visitor_says(50, 800, CHATTY)
                post(stack, f"{SETTINGS}/try", {"settings": example(), "text": CHATTY})
                changed = example()
                changed["delivery"]["daily_send_cap"] = 12
                publish(stack, changed, 1)
                broken = example()
                broken["history"] = {"turns": 4}
                SqlAlchemySettingsVersions(stack.parts.store._engine).save(
                    broken, base=2, author="Dana", note="", source="console"
                )
                stack.visitor_says(51, 801, CHATTY)
            assert "Zinnia" not in caplog.text
            assert "quarry" not in caplog.text
            assert "Zinnia" not in json.dumps([r.to_dict() for r in stack.audit.records])
        finally:
            stack.parts.store.close()


class TestWithoutVersions:
    def test_a_service_given_a_configuration_object_keeps_no_versions(self, tmp_path: Path) -> None:
        stack = build_stack(tmp_path, config=ClientConfig.from_mapping(example()))
        try:
            assert get(stack, SETTINGS).status_code == 503
            assert publish(stack, example(), 1).status_code == 503
        finally:
            stack.parts.store.close()


class TestTheGoldenSetJudge:
    """Behind a gateway the judge is the service's own model, called with the service's key."""

    def judge(self, env: dict[str, str], api_base: str, monkeypatch: pytest.MonkeyPatch) -> Any:
        from inbox_core.adapters import litellm as adapter
        from inbox_core.chatwoot.app import judge_for

        monkeypatch.setattr(adapter, "load_completion", lambda: None)
        monkeypatch.setattr(adapter, "model_supports_temperature", lambda _: False)
        return judge_for(
            ClientConfig.from_mapping(example()),
            env,
            "litellm",
            "litellm_proxy/assistant",
            api_base,
        )

    def test_behind_a_gateway_it_uses_the_services_model_and_key(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        judge = self.judge(
            {"INBOX_CORE_MODEL_API_KEY": "made-up-gateway-key"},
            "http://gateway.example",
            monkeypatch,
        )
        assert judge.model == "litellm_proxy/assistant"
        assert judge._api_key == "made-up-gateway-key"
        assert judge._api_base == "http://gateway.example"

    def test_the_services_model_timeout_bounds_every_judge_call(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        env = {"INBOX_CORE_MODEL_API_KEY": "made-up-gateway-key"}
        unset = self.judge(env, "http://gateway.example", monkeypatch)
        timed = self.judge(
            {**env, "INBOX_CORE_MODEL_TIMEOUT": "42"}, "http://gateway.example", monkeypatch
        )
        assert unset._timeout == 30.0
        assert timed._timeout == 42.0

    def test_a_named_judge_model_wins(self, monkeypatch: pytest.MonkeyPatch) -> None:
        judge = self.judge(
            {"INBOX_CORE_JUDGE_MODEL": "litellm_proxy/judge"}, "http://gateway.example", monkeypatch
        )
        assert judge.model == "litellm_proxy/judge"

    def test_without_a_gateway_it_is_the_evaluations_default_judge(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from inbox_core.evals.cli import DEFAULT_JUDGE_MODEL

        assert self.judge({}, "", monkeypatch).model == DEFAULT_JUDGE_MODEL

    def test_a_service_with_no_real_model_has_no_judge(self) -> None:
        from inbox_core.chatwoot.app import judge_for

        assert (
            judge_for(ClientConfig.from_mapping(example()), {}, "example-keywords", "", "") is None
        )
