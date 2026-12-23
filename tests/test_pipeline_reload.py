"""Swapping a pipeline's settings in place while messages are being handled.

Intent: the captain asked that a settings change swaps the classifier, handlers,
notifications and fallback delivery in place while the store, guards, leases,
send caps and hand-off actions are kept, and that a version that does not fit
changes nothing.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from inbox_core.config import ConfigError
from inbox_core.delivery import DeliveryMode
from inbox_core.handlers import HandlerRegistry, Template
from inbox_core.messages import IncomingMessage
from inbox_core.testing.fakes import FakeClassifier, signals
from inbox_core.triage import TriageSignals
from tests.helpers import message
from tests.test_pipeline import QUESTION, Harness, config, harness, registry


def reload(h: Harness, **changes: Any) -> None:
    values: dict[str, Any] = {
        "config": h.pipeline.config,
        "classifier": h.classifier,
        "handlers": registry(),
        "notifications": None,
        "alerts": None,
        "history": None,
    }
    values.update(changes)
    h.pipeline.reload(**values)


class TestReload:
    def test_the_next_message_runs_under_the_new_classifier(self) -> None:
        h = harness()
        assert h.pipeline.process(message(QUESTION, message_id="m1")).decision == "answered"
        other = FakeClassifier(default=signals("booking"))
        reload(h, classifier=other)
        record = h.pipeline.process(message(QUESTION, message_id="m2"))
        assert record.decision == "handed_off"
        assert other.calls == 1
        assert h.classifier.calls == 1

    def test_a_template_swapped_in_answers_with_its_new_words(self) -> None:
        h = harness()
        h.pipeline.process(message(QUESTION, message_id="m1"))
        assert "Tuesday to Saturday" in h.sink.sent[-1].text
        reload(h, handlers=HandlerRegistry({"faq": Template({"en": "Fresh words."})}))
        h.pipeline.process(message(QUESTION, message_id="m2", thread="t2"))
        assert h.sink.sent[-1].text == "Fresh words."

    def test_the_delivery_mode_and_caps_follow_the_new_settings(self) -> None:
        h = harness(client=config("draft"))
        assert h.pipeline.modes.resolve().mode is DeliveryMode.DRAFT
        reload(h, config=config("auto", daily_send_cap=7, per_sender_daily_cap=1))
        assert h.pipeline.modes.resolve().mode is DeliveryMode.AUTO
        assert h.pipeline.config.delivery.daily_send_cap == 7
        record = h.pipeline.process(message(QUESTION, message_id="m1"))
        assert record.delivery == "sent"

    def test_the_store_the_guards_and_the_counts_are_the_ones_already_running(self) -> None:
        h = harness(client=config("auto", per_sender_daily_cap=1))
        h.pipeline.process(message(QUESTION, message_id="m1", address="a@example.com"))
        store, guards = h.pipeline._store, h.pipeline._guards
        reload(h)
        assert h.pipeline._store is store
        assert h.pipeline._guards is guards
        # The sender's send already counted against the cap it had before the swap.
        record = h.pipeline.process(
            message(QUESTION, message_id="m2", address="a@example.com", thread="t2")
        )
        assert record.delivery != "sent"

    def test_a_message_in_flight_finishes_under_the_settings_it_began_with(self) -> None:
        h = harness()
        fresh = HandlerRegistry({"faq": Template({"en": "Fresh words."})})

        class Swapping:
            name = "swapping"

            def classify(self, message: IncomingMessage) -> TriageSignals:
                # A publish lands while this message is being classified.
                reload(h, classifier=h.classifier, handlers=fresh)
                return signals("faq")

        reload(h, classifier=Swapping())
        record = h.pipeline.process(message(QUESTION, message_id="m1"))
        assert record.decision == "answered"
        assert "Tuesday to Saturday" in h.sink.sent[-1].text
        h.pipeline.process(message(QUESTION, message_id="m2", thread="t2"))
        assert h.sink.sent[-1].text == "Fresh words."

    def test_parts_that_do_not_fit_the_settings_change_nothing(self) -> None:
        h = harness()
        before = h.pipeline.config
        stale = HandlerRegistry({"booking": Template({"en": "hi"})})
        with pytest.raises(ConfigError):
            reload(h, handlers=stale)
        assert h.pipeline.config is before
        assert h.pipeline.process(message(QUESTION, message_id="m1")).decision == "answered"

    def test_history_settings_without_a_history_reader_change_nothing(self) -> None:
        h = harness()
        with_history = dataclasses.replace(
            h.pipeline.config, history=dataclasses.replace(h.pipeline.config.history, turns=4)
        )
        with pytest.raises(ConfigError):
            reload(h, config=with_history)
        assert h.pipeline.config.history.enabled is False
