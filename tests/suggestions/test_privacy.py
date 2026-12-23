"""The privacy sweep over suggestions: a person's words reach no log, exception or record.

Intent: INC-134's plan - logs, exceptions and audit hold only ids, reason codes and counts; the
sweep covers the handed-off message, the person's reply and the written text.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest

from inbox_core.handlers import ExtractiveGenerator, GroundedAnswer, HandlerRegistry
from inbox_core.knowledge import InMemoryRetriever
from inbox_core.pipeline import AuditSink, Notifier, Pipeline
from inbox_core.suggestions import SuggestionAdmin, SuggestionRequest, SuggestionWriter
from inbox_core.suggestions.types import SuggestionDraft
from inbox_core.testing.fakes import FakeClassifier, RecordingSink, signals
from inbox_core.testing.privacy import PrivacyLeak, SuggestionRig, run_suggestion_sweep
from tests.helpers import bike_config, message
from tests.suggestions.support import FakeEvidence, FakeSuggester, draft_of, sql_or_memory
from tests.test_pipeline import ENTRIES, config
from tests.test_store import Clock

REPLY = "We rent cargo bikes for a weekend at 40 dollars a day, bookable at the workshop."
CORPUS = tuple(
    message(
        text,
        message_id=f"v-{n}",
        thread=f"conv-{n}",
        address=f"person{n}@example.com",
    )
    for n, text in enumerate(
        (
            "Do you rent out cargo bikes for a weekend away?",
            "Can I hire a cargo bike for my daughter next month?",
        )
    )
)


class Talkative(FakeSuggester):
    """A suggester that writes a person's words where it must not, in one chosen way."""

    def __init__(self, how: str) -> None:
        super().__init__()
        self.how = how

    def suggest(self, request: SuggestionRequest) -> SuggestionDraft:
        if self.how == "log":
            logging.getLogger("inbox_core.suggestions").info("asked %s", request.question)
        self.calls += 1
        if self.how == "raise_once" and self.calls == 2:
            raise RuntimeError(request.replies[0])
        return draft_of()


def builder(
    suggester: FakeSuggester, tmp_path: Path
) -> Callable[[Notifier, AuditSink], SuggestionRig]:
    def build(notifier: Notifier, audit: AuditSink) -> SuggestionRig:
        clock = Clock()
        store = sql_or_memory("memory", tmp_path, clock)
        pipeline = Pipeline(
            config=config("auto"),
            classifier=FakeClassifier(default=signals("faq")),
            handlers=HandlerRegistry(
                {
                    "faq": GroundedAnswer(
                        InMemoryRetriever(ENTRIES), ExtractiveGenerator(), min_score=0.5
                    )
                }
            ),
            sink=RecordingSink(),
            store=store,
            notifier=notifier,
            audit=audit,
            suggestions=store,
            sleep=lambda _: None,
            clock=lambda: clock.now,
        )
        return SuggestionRig(
            pipeline=pipeline,
            writer=SuggestionWriter(
                suggestions=store,
                store=store,
                suggester=suggester,
                evidence=FakeEvidence(replies=(REPLY,)),
                config=bike_config,
                cipher=store._cipher,
                clock=lambda: clock.now,
            ),
            admin=SuggestionAdmin(
                store, config=bike_config, cipher=store._cipher, clock=lambda: clock.now
            ),
            advance=lambda: setattr(clock, "now", clock.now + timedelta(hours=25)),
        )

    return build


def test_writing_and_reviewing_suggestions_writes_no_message_down(
    caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    report = run_suggestion_sweep(builder(FakeSuggester(), tmp_path), CORPUS, (REPLY,), caplog)
    assert report.processed == len(CORPUS)
    assert report.log_records > 0
    assert "write reports" in report.places
    assert report.checked_phrases >= len(CORPUS)


def test_the_sweep_catches_a_suggester_that_logs_a_persons_words(
    caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    with pytest.raises(PrivacyLeak, match="log records"):
        run_suggestion_sweep(builder(Talkative("log"), tmp_path), CORPUS, (REPLY,), caplog)


def test_a_model_error_that_carries_the_prompt_leaves_no_trace_of_it(
    caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    flaky = Talkative("raise_once")
    report = run_suggestion_sweep(builder(flaky, tmp_path), CORPUS, (REPLY,), caplog)
    assert report.escaped_exceptions == 0
    assert flaky.calls == 2


def test_a_sweep_where_nothing_was_written_is_refused_as_vacuous(
    caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    refusing = FakeSuggester(draft=draft_of(one_off=True))
    with pytest.raises(PrivacyLeak, match="vacuous"):
        run_suggestion_sweep(builder(refusing, tmp_path), CORPUS, (REPLY,), caplog)
