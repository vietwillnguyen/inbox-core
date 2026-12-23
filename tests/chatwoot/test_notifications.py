"""Notifications from the Chatwoot service: wired from the config, linking into Chatwoot.

Apprise is driven through its own custom-notification decorator (registered by
``tests.test_notify``), so nothing is sent anywhere.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from inbox_core.chatwoot import __main__ as command
from inbox_core.examples.demo import EXAMPLE_DIR
from tests.chatwoot.conftest import CHATWOOT_ORIGIN, build_stack
from tests.chatwoot.test_operations import env
from tests.test_notify import RECEIVED

DAMAGE = "The drill I borrowed stopped working and burned my hand"
QUESTION = "What are your opening hours?"


def notifying(tmp_path: Path, *, link: str = "", reminders: bool = False) -> Path:
    """The worked example's configuration with a ``[notifications]`` section."""
    text = (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
    events = '["hand_off", "draft_held", "reminder"]' if reminders else '["hand_off", "draft_held"]'
    section = f'\n[notifications]\nurls = ["inboxcoretest://${{CW_NOTIFY}}/"]\nevents = {events}\n'
    if reminders:
        section += "remind_after_minutes = 30\n"
    if link:
        section += f'link = "{link}"\n'
    path = tmp_path / "notifying.toml"
    path.write_text(text + section)
    return path


@pytest.fixture(autouse=True)
def clear() -> None:
    RECEIVED.clear()


class TestTheService:
    def test_a_hand_off_is_notified_with_a_link_to_the_conversation(self, tmp_path: Path) -> None:
        stack = build_stack(
            tmp_path,
            env={"INBOX_CORE_CONFIG": str(notifying(tmp_path)), "CW_NOTIFY": "staff"},
        )
        stack.visitor_says(11, 201, DAMAGE)
        record = stack.audit.records[-1]
        assert (record.decision, record.notifications) == ("handed_off", ("hand_off:sent",))
        (sent,) = RECEIVED
        assert f"Open: {CHATWOOT_ORIGIN}/app/accounts/1/conversations/11" in sent["body"]
        assert "Category: damage_report" in sent["body"]
        assert "drill" not in json.dumps(RECEIVED)
        assert "burned" not in json.dumps(RECEIVED)
        stack.parts.store.close()

    def test_a_held_draft_is_notified(self, tmp_path: Path) -> None:
        stack = build_stack(
            tmp_path,
            mode="draft",
            env={"INBOX_CORE_CONFIG": str(notifying(tmp_path)), "CW_NOTIFY": "staff"},
        )
        stack.visitor_says(10, 200, QUESTION)
        assert stack.audit.records[-1].notifications == ("draft_held:sent",)
        assert "Event: draft_held" in RECEIVED[0]["body"]
        assert "/conversations/10" in RECEIVED[0]["body"]
        stack.parts.store.close()

    def test_the_clients_own_link_template_wins(self, tmp_path: Path) -> None:
        config = notifying(tmp_path, link="https://ops.example/c/{thread_key}")
        stack = build_stack(tmp_path, env={"INBOX_CORE_CONFIG": str(config), "CW_NOTIFY": "staff"})
        stack.visitor_says(11, 201, DAMAGE)
        assert "Open: https://ops.example/c/11" in RECEIVED[0]["body"]
        stack.parts.store.close()

    def test_a_failing_notification_changes_nothing_in_chatwoot(self, tmp_path: Path) -> None:
        (tmp_path / "a").mkdir()
        (tmp_path / "b").mkdir()
        quiet = build_stack(tmp_path / "a")
        failing = build_stack(
            tmp_path / "b",
            env={"INBOX_CORE_CONFIG": str(notifying(tmp_path)), "CW_NOTIFY": "fail"},
        )
        for stack in (quiet, failing):
            stack.visitor_says(11, 201, DAMAGE)
        assert [w[:2] for w in failing.chatwoot.writes] == [w[:2] for w in quiet.chatwoot.writes]
        record = failing.audit.records[-1]
        assert record.decision == "handed_off"
        assert record.handoff_failures == ("notification",)
        quiet.parts.store.close()
        failing.parts.store.close()

    def test_without_the_section_nothing_is_built(self, tmp_path: Path) -> None:
        stack = build_stack(tmp_path)
        stack.visitor_says(11, 201, DAMAGE)
        assert stack.audit.records[-1].notifications == ()
        assert RECEIVED == []
        stack.parts.store.close()


class TestTheChannelChecks:
    """The demo's smoke test names its contacts ``inbox-core-check-...`` (deploy/demo/smoke.py).

    Their hand-offs and held drafts must alert nobody and be assigned to nobody,
    while everything else about them is as for any visitor.
    """

    @pytest.mark.parametrize(
        ("mode", "text", "decision", "event"),
        [
            ("auto", DAMAGE, "handed_off", "hand_off"),
            ("draft", QUESTION, "answer_held", "draft_held"),
        ],
    )
    @pytest.mark.parametrize("name", ["Visitor", "inbox-core-check-0123abcd"])
    def test_a_checks_hand_off_or_held_draft_alerts_and_assigns_nobody(
        self, tmp_path: Path, mode: str, text: str, decision: str, event: str, name: str
    ) -> None:
        stack = build_stack(
            tmp_path,
            mode=mode,
            env={"INBOX_CORE_CONFIG": str(notifying(tmp_path)), "CW_NOTIFY": "staff"},
        )
        stack.chatwoot.conversation(12, contact_name=name)
        stack.visitor_says(12, 202, text)
        record = stack.audit.records[-1]
        assigned = [w for w in stack.chatwoot.writes if w[0] == "assign"]
        statuses = [w[2] for w in stack.chatwoot.writes if w[0] == "status"]
        assert record.decision == decision
        assert "open" in statuses
        if name.startswith("inbox-core-check-"):
            assert (record.notifications, RECEIVED, assigned) == ((), [], [])
        else:
            assert record.notifications == (f"{event}:sent",)
            assert len(RECEIVED) == 1
            assert assigned == [("assign", 12, 5)]
        stack.parts.store.close()


class TestTheOperatorsAlertUrl:
    """``INBOX_CORE_ALERT_URL``: the operator hears of hand-offs, held drafts, a failing model."""

    def test_a_client_without_notifications_still_alerts_the_operator(self, tmp_path: Path) -> None:
        stack = build_stack(tmp_path, env={"INBOX_CORE_ALERT_URL": "inboxcoretest://ops/"})
        stack.visitor_says(11, 201, DAMAGE)
        assert stack.audit.records[-1].notifications == ("hand_off:sent",)
        (sent,) = RECEIVED
        assert sent["url"].startswith("inboxcoretest://ops")
        assert f"Open: {CHATWOOT_ORIGIN}/app/accounts/1/conversations/11" in sent["body"]
        assert "drill" not in json.dumps(RECEIVED)
        stack.parts.store.close()

    def test_a_held_draft_reaches_the_operator(self, tmp_path: Path) -> None:
        stack = build_stack(
            tmp_path, mode="draft", env={"INBOX_CORE_ALERT_URL": "inboxcoretest://ops/"}
        )
        stack.visitor_says(10, 200, QUESTION)
        assert stack.audit.records[-1].notifications == ("draft_held:sent",)
        assert "Event: draft_held" in RECEIVED[0]["body"]
        stack.parts.store.close()

    def test_the_clients_own_urls_are_notified_as_well(self, tmp_path: Path) -> None:
        stack = build_stack(
            tmp_path,
            env={
                "INBOX_CORE_CONFIG": str(notifying(tmp_path)),
                "CW_NOTIFY": "staff",
                "INBOX_CORE_ALERT_URL": "inboxcoretest://ops/",
            },
        )
        stack.visitor_says(11, 201, DAMAGE)
        assert sorted(item["url"].split("/")[2] for item in RECEIVED) == ["ops", "staff"]
        stack.parts.store.close()

    def test_a_spent_model_budget_is_alerted_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from typing import Any

        def completion(**kwargs: Any) -> Any:
            # The gateway's refusal once DEMO_DAILY_BUDGET_USD is spent.
            raise RuntimeError(
                "litellm.BadRequestError: No deployments available - crossed budget: "
                "deployment openrouter is over its max_budget"
            )

        monkeypatch.setattr("inbox_core.adapters.litellm.load_completion", lambda: completion)
        stack = build_stack(
            tmp_path,
            env={
                "INBOX_CORE_CLASSIFIER": "litellm",
                "INBOX_CORE_ALERT_URL": "inboxcoretest://ops/",
            },
        )
        stack.visitor_says(41, 1, "When are you open?")
        stack.visitor_says(42, 2, "And on Sunday?")
        first, second = stack.audit.records[-2:]
        assert first.classifier == second.classifier == "unavailable"
        assert "model_budget:sent" in first.notifications
        assert not any(n.startswith("model_") for n in second.notifications)
        alerts = [item for item in RECEIVED if "Alert: model_budget" in item["body"]]
        assert len(alerts) == 1
        assert "daily model budget is used up" in alerts[0]["title"]
        assert "When are you open" not in json.dumps(RECEIVED)
        stack.parts.store.close()

    def test_without_it_no_model_alert_is_built(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from typing import Any

        def completion(**kwargs: Any) -> Any:
            raise RuntimeError("No deployments available - crossed budget")

        monkeypatch.setattr("inbox_core.adapters.litellm.load_completion", lambda: completion)
        stack = build_stack(tmp_path, env={"INBOX_CORE_CLASSIFIER": "litellm"})
        stack.visitor_says(41, 1, "When are you open?")
        assert stack.audit.records[-1].notifications == ()
        assert RECEIVED == []
        stack.parts.store.close()

    def test_a_url_apprise_refuses_turns_alerts_off_and_the_service_still_starts(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level("WARNING", logger="inbox_core.chatwoot"):
            stack = build_stack(
                tmp_path, mode="draft", env={"INBOX_CORE_ALERT_URL": "no-scheme-secret-token"}
            )
        assert "INBOX_CORE_ALERT_URL is not a URL Apprise accepts" in caplog.text
        assert "secret-token" not in caplog.text
        stack.visitor_says(10, 200, QUESTION)
        assert stack.audit.records[-1].notifications == ()
        assert RECEIVED == []
        stack.parts.store.close()


class TestTheRemindCommand:
    def test_it_reminds_once_about_a_hand_off_left_waiting(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from sqlalchemy import create_engine

        from inbox_core.store.sqlalchemy import SqlAlchemyConversationStore, create_schema

        values = env(
            tmp_path,
            INBOX_CORE_CONFIG=str(notifying(tmp_path, reminders=True)),
            CW_NOTIFY="staff",
        )
        for key, value in values.items():
            monkeypatch.setenv(key, value)
        engine = create_engine(values["INBOX_CORE_DATABASE_URL"])
        create_schema(engine)
        hour_ago = datetime.now(UTC) - timedelta(hours=1)
        store = SqlAlchemyConversationStore(engine, clock=lambda: hour_ago)
        conversation = store.conversation_for("chatwoot", "42", "sender")
        store.pause(conversation.id, "needs_executive: executive category damage_report")
        engine.dispose()

        assert command.main(["remind"]) == 0
        assert json.loads(capsys.readouterr().out)["sent"] == 1
        assert command.main(["remind"]) == 0
        assert json.loads(capsys.readouterr().out)["already_reminded"] == 1
        (sent,) = RECEIVED
        assert "Event: reminder" in sent["body"]
        assert "Tier: needs_executive" in sent["body"]
        assert f"{CHATWOOT_ORIGIN}/app/accounts/1/conversations/42" in sent["body"]

    def test_it_follows_a_console_change_to_the_reminders_in_the_same_database(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The mounted file has no reminder event; the newest saved version does."""
        from sqlalchemy import create_engine

        from inbox_core.config import read_config_mapping
        from inbox_core.settings_versions import SqlAlchemySettingsVersions
        from inbox_core.store.sqlalchemy import create_schema

        # Both calls write one path, so the reminding settings are read first.
        reminding = dict(read_config_mapping(notifying(tmp_path, reminders=True)))
        values = env(tmp_path, INBOX_CORE_CONFIG=str(notifying(tmp_path)), CW_NOTIFY="staff")
        for key, value in values.items():
            monkeypatch.setenv(key, value)
        engine = create_engine(values["INBOX_CORE_DATABASE_URL"])
        create_schema(engine)
        SqlAlchemySettingsVersions(engine).save(
            reminding, base=0, author="Dana", note="", source="console"
        )
        engine.dispose()

        assert command.main(["remind"]) == 0
        assert json.loads(capsys.readouterr().out)["sent"] == 0

    def test_it_refuses_a_config_without_reminders(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        values = env(tmp_path, INBOX_CORE_CONFIG=str(notifying(tmp_path)), CW_NOTIFY="staff")
        for key, value in values.items():
            monkeypatch.setenv(key, value)
        with pytest.raises(SystemExit):
            command.main(["remind"])
