"""Operator alerts: the service tells whoever runs it when the model stops answering.

Every message then goes to a person with the holding message, which visitors
see and staff may not notice for hours. The alert is sent once a day for each
kind, holds fixed phrases only, and never changes what happens to the message.
"""

from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime, timedelta

import pytest

from inbox_core.alerts import (
    ALERT_URL_SETTING,
    OperatorAlerts,
    model_failure_kind,
    with_operator_alerts,
)
from inbox_core.config import NotificationPolicy
from inbox_core.crypto import FieldCipher
from inbox_core.notify import RecordingTransport
from inbox_core.store.memory import InMemoryConversationStore
from inbox_core.testing.fakes import FakeClassifier
from inbox_core.triage import TriageUnavailable
from tests.helpers import bike_config, message
from tests.test_pipeline import QUESTION, harness

BUDGET = TriageUnavailable(
    "LiteLLM classification failed for msg-1: BadRequestError (HTTP 400): "
    "No deployments available - crossed budget: deployment openrouter spend 1.02 > 1.00"
)
DOWN = TriageUnavailable("LiteLLM classification failed for msg-1: APIConnectionError: refused")
NOON = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self, now: datetime = NOON) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def store() -> InMemoryConversationStore:
    return InMemoryConversationStore(cipher=FieldCipher({"k1": secrets.token_bytes(32)}, "k1"))


def alerts(
    transport: RecordingTransport, clock: Clock, kept: InMemoryConversationStore | None = None
) -> OperatorAlerts:
    claims = kept or store()
    return OperatorAlerts(
        transport,
        organisation="Example Bike Workshop",
        claim=claims.claim_reminder,
        release=claims.release_reminder,
        clock=clock,
    )


class TestTheKind:
    def test_the_gateways_budget_refusal_is_the_budget(self) -> None:
        assert model_failure_kind(BUDGET) == "model_budget"

    def test_the_shared_daily_caps_refusal_is_the_budget(self) -> None:
        # deploy/demo/litellm/spend_cap.py, counted across every route.
        refusal = TriageUnavailable(
            "LiteLLM classification failed for msg-1: RateLimitError (HTTP 429): "
            "the daily model budget is spent: 1.0021 of 1.00 US dollars"
        )
        assert model_failure_kind(refusal) == "model_budget"

    def test_anything_else_is_the_model_being_unavailable(self) -> None:
        assert model_failure_kind(DOWN) == "model_unavailable"
        assert model_failure_kind(KeyError("category")) == "model_unavailable"


class TestOperatorAlerts:
    def test_the_spent_budget_is_announced_in_fixed_phrases(self) -> None:
        transport = RecordingTransport()
        assert alerts(transport, Clock()).model_unavailable(BUDGET) == "sent"
        ((title, body),) = transport.sent
        assert title == "Example Bike Workshop: the daily model budget is used up"
        assert "Alert: model_budget" in body
        assert "holding message" in body
        # Nothing from the provider's text: it can echo a prompt or a key.
        assert "deployment" not in body
        assert "1.02" not in body

    def test_once_a_day_for_each_kind(self) -> None:
        transport = RecordingTransport()
        clock = Clock()
        sender = alerts(transport, clock)
        assert sender.model_unavailable(BUDGET) == "sent"
        assert sender.model_unavailable(BUDGET) == "already"
        assert sender.model_unavailable(DOWN) == "sent"
        clock.now += timedelta(days=1)
        assert sender.model_unavailable(BUDGET) == "sent"
        assert [title.split(": ", 1)[1] for title, _ in transport.sent] == [
            "the daily model budget is used up",
            "the model cannot be reached",
            "the daily model budget is used up",
        ]

    def test_the_once_a_day_holds_across_restarts(self) -> None:
        kept = store()
        first, second = RecordingTransport(), RecordingTransport()
        assert alerts(first, Clock(), kept).model_unavailable(BUDGET) == "sent"
        assert alerts(second, Clock(), kept).model_unavailable(BUDGET) == "already"
        assert second.sent == []

    def test_a_failed_send_is_tried_again_by_the_next_message(self) -> None:
        transport = RecordingTransport(fail=True)
        sender = alerts(transport, Clock())
        with pytest.raises(ConnectionError):
            sender.model_unavailable(BUDGET)
        transport.fail = False
        assert sender.model_unavailable(BUDGET) == "sent"


class TestInThePipeline:
    def test_a_spent_budget_hands_off_as_before_and_alerts_once(self) -> None:
        transport = RecordingTransport()
        clock = Clock()
        kept = store()
        h = harness(
            classifier=FakeClassifier(fail_with=BUDGET),
            store=kept,
            alerts=alerts(transport, clock, kept),
        )
        first = h.pipeline.process(message(QUESTION, message_id="m1", thread="c1"))
        second = h.pipeline.process(message(QUESTION, message_id="m2", thread="c2"))
        assert (first.decision, first.classifier) == ("handed_off", "unavailable")
        assert (second.decision, second.classifier) == ("handed_off", "unavailable")
        assert first.notifications == ("model_budget:sent",)
        assert second.notifications == ()
        assert len(transport.sent) == 1
        assert QUESTION not in json.dumps(transport.sent)

    def test_a_failing_alert_changes_nothing_about_the_message(self) -> None:
        kept = store()
        h = harness(
            classifier=FakeClassifier(fail_with=DOWN),
            store=kept,
            alerts=alerts(RecordingTransport(fail=True), Clock(), kept),
        )
        record = h.pipeline.process(message(QUESTION))
        assert record.decision == "handed_off"
        assert record.reason == "classifier unavailable"
        assert record.notifications == ("model_unavailable:failed",)
        assert len(h.sink.sent) == 1

    def test_an_answering_model_sends_no_alert(self) -> None:
        transport = RecordingTransport()
        kept = store()
        h = harness(store=kept, alerts=alerts(transport, Clock(), kept))
        assert h.pipeline.process(message(QUESTION)).decision == "answered"
        assert transport.sent == []


class TestTheOperatorsUrl:
    def test_without_it_the_clients_notifications_are_unchanged(self) -> None:
        client = bike_config()
        assert with_operator_alerts(client, {}) is client
        assert with_operator_alerts(client, {ALERT_URL_SETTING: "  "}) is client

    def test_a_client_without_notifications_gets_hand_offs_and_held_drafts(self) -> None:
        policy = with_operator_alerts(bike_config(), {ALERT_URL_SETTING: "json://x"}).notifications
        assert policy.urls == ("${INBOX_CORE_ALERT_URL}",)
        assert policy.events == frozenset({"hand_off", "draft_held"})

    def test_a_clients_own_urls_and_settings_are_kept(self) -> None:
        import dataclasses

        own = NotificationPolicy(
            urls=("json://${CLIENT_HOOK}",),
            events=frozenset({"hand_off", "reminder"}),
            remind_after_minutes=30,
            link="https://ops.example/{thread_key}",
        )
        client = dataclasses.replace(bike_config(), notifications=own)
        policy = with_operator_alerts(client, {ALERT_URL_SETTING: "json://x"}).notifications
        assert policy.urls == ("json://${CLIENT_HOOK}", "${INBOX_CORE_ALERT_URL}")
        assert (policy.events, policy.remind_after_minutes, policy.link) == (
            own.events,
            30,
            own.link,
        )
        # Applying it twice adds the URL once.
        again = with_operator_alerts(
            dataclasses.replace(client, notifications=policy), {ALERT_URL_SETTING: "json://x"}
        )
        assert again.notifications.urls == policy.urls
