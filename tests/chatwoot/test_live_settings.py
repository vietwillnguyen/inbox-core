"""Settings changed while the service runs: versions, live swap, checks, endpoints.

Intent: the captain asked that an administrator can create, change and remove
every client.toml setting while the service runs, live in seconds with no
restart, as numbered versions validated whole, each recording who, when, a
note, its source and the changed key names; a publish names its base and a
stale one is refused with what changed; the classifier, handlers,
notifications and fallback delivery are rebuilt in place; each message reads
the live version so every worker catches up; a version that fails to build
changes nothing and alerts the operator; message content is never logged.
"""

from __future__ import annotations

import copy
import json
import logging
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from inbox_core.alerts import OperatorAlerts
from inbox_core.chatwoot.service import CHANNEL
from inbox_core.config import ClientConfig, read_config_mapping
from inbox_core.examples.demo import EXAMPLE_DIR
from inbox_core.settings_versions import SqlAlchemySettingsVersions
from tests.chatwoot.conftest import PUBLIC_ORIGIN, Stack, build_stack
from tests.chatwoot.fake import ADMIN_TOKEN, OTHER_AGENT_TOKEN
from tests.chatwoot.test_tab import bearer, session_of

HOURS = "What are your opening hours?"
JOIN = "How do I join the library as a member?"
CHATTY = "Zinnia-0417 unique words a visitor typed about the quarry gate"
SETTINGS = "/tab/assistant/settings"


def example() -> dict[str, Any]:
    return copy.deepcopy(dict(read_config_mapping(EXAMPLE_DIR / "client.toml")))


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
        assert view["checks"] == "by_risk"
        (only,) = get(live, f"{SETTINGS}/versions").json()["versions"]
        assert only["version"] == 1
        assert only["changed"] == []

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
        # code_only: the point here is the swap; the golden set's gate is tested apart.
        stack = build_stack(tmp_path, mode="", env={"INBOX_CORE_PUBLISH_CHECKS": "code_only"})
        try:
            assert get(stack, SETTINGS).json()["checks"] == "code_only"
            stack.visitor_says(32, 602, HOURS)
            assert stack.chatwoot.public_messages(32) == []
            changed = example()
            changed["delivery"]["mode"] = "auto"
            assert publish(stack, changed, 1, "go automatic").status_code == 200
            stack.visitor_says(33, 603, HOURS)
            assert len(stack.chatwoot.public_messages(33)) == 1
            assert stack.chatwoot.public_messages(32) == []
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

    def test_widening_with_no_golden_set_is_refused(self, live: Stack) -> None:
        wider = example()
        wider["triage"]["confidence_threshold"] = 0.4
        response = publish(live, wider, 1)
        assert response.status_code == 422
        golden = next(c for c in response.json()["checks"] if c["name"] == "golden_set")
        assert golden["status"] == "failed"
        assert "no golden set" in golden["detail"]
        assert get(live, SETTINGS).json()["version"] == 1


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

    def test_a_restore_that_lets_the_assistant_answer_more_takes_the_same_checks(
        self, live: Stack
    ) -> None:
        narrow = example()
        narrow["delivery"]["daily_send_cap"] = 12
        assert publish(live, narrow, 1).status_code == 200
        response = post(live, f"{SETTINGS}/restore", {"version": 1, "base": 2})
        assert response.status_code == 422
        assert response.json()["widened"] == ["delivery.daily_send_cap"]
        assert get(live, SETTINGS).json()["version"] == 2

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
