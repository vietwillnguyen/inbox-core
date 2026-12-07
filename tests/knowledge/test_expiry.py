"""An entry's optional expiry: the field, the ``Expires:`` line, and answers that skip it."""

from __future__ import annotations

import dataclasses
import re
from datetime import UTC, date, datetime
from typing import Any

import pytest

from inbox_core.handlers import ExtractiveGenerator, GroundedAnswer, HandlerRequest
from inbox_core.knowledge import (
    InMemoryRetriever,
    KnowledgeEntry,
    load_markdown_knowledge,
    parse_markdown_knowledge,
)
from inbox_core.knowledge.sync import render
from inbox_core.triage import TriageDecision
from tests.helpers import bike_config, message

EVENT = KnowledgeEntry(
    "ig-1",
    "Upcoming event: tune-up morning",
    "Upcoming event on Saturday 20 December 2025: a free tune-up morning.",
    ("event",),
    "https://bikes.example/events",
    date(2025, 12, 20),
)


class TestEntry:
    def test_an_entry_without_expiry_is_always_current(self) -> None:
        entry = KnowledgeEntry("a", "Hours", "Open 9 to 6.")
        assert entry.expires is None
        assert entry.is_current(date(2999, 1, 1))

    def test_an_entry_is_current_through_its_last_day_only(self) -> None:
        assert EVENT.is_current(date(2025, 12, 19))
        assert EVENT.is_current(date(2025, 12, 20))
        assert not EVENT.is_current(date(2025, 12, 21))

    @pytest.mark.parametrize("value", ["2025-12-20", datetime(2025, 12, 20, tzinfo=UTC), 20251220])
    def test_expires_must_be_a_date(self, value: Any) -> None:
        with pytest.raises(ValueError, match="expires must be a date"):
            KnowledgeEntry("a", "Hours", "Open.", expires=value)


class TestFileFormat:
    def test_the_expiry_survives_the_file_format(self) -> None:
        text = render([EVENT])
        assert "URL: https://bikes.example/events\nExpires: 2025-12-20\nUpcoming event" in text
        assert parse_markdown_knowledge(text) == (EVENT,)

    def test_the_three_header_lines_may_come_in_any_order(self) -> None:
        text = (
            "## ig-1 Tune-up morning\nexpires: 2025-12-20\nURL: https://bikes.example/events\n"
            "Keywords: event\nA free tune-up morning.\n"
        )
        (entry,) = parse_markdown_knowledge(text)
        assert (entry.expires, entry.url, entry.keywords, entry.text) == (
            date(2025, 12, 20),
            "https://bikes.example/events",
            ("event",),
            "A free tune-up morning.",
        )

    @pytest.mark.parametrize(
        "value", ["2025-02-30", "20/12/2025", "next week", "2025-12-20T10:00", ""]
    )
    def test_an_expiry_that_is_not_a_date_is_refused(self, value: str) -> None:
        with pytest.raises(ValueError, match=r"'ig-1' has an expiry that is not a YYYY-MM-DD date"):
            parse_markdown_knowledge(f"## ig-1 Tune-up\nExpires: {value}\nA tune-up morning.\n")

    def test_a_file_without_expiry_lines_reads_as_before(self, tmp_path: Any) -> None:
        path = tmp_path / "kb.md"
        path.write_text("## KB-01 Hours\nKeywords: open\nOpen 9 to 6.\n", encoding="utf-8")
        assert load_markdown_knowledge(path) == (
            KnowledgeEntry("KB-01", "Hours", "Open 9 to 6.", ("open",)),
        )

    def test_a_reader_that_predates_expiry_keeps_keywords_and_url(self) -> None:
        # The reader before the Expires line looked at two header lines for
        # Keywords and URL only; the expiry comes last so it reads as text.
        block = render([EVENT]).split("## ", 1)[1]
        head = block.splitlines()[1:3]
        assert re.match(r"^Keywords: ", head[0])
        assert re.match(r"^URL: ", head[1])

    def test_an_expired_entry_changes_the_diff_like_any_field(self) -> None:
        moved = dataclasses.replace(EVENT, expires=date(2025, 12, 21))
        assert moved != EVENT


def _request(config: Any) -> HandlerRequest:
    decision = TriageDecision("faq", "en", 0.9, False, False, "test", tier="auto_answer")
    return HandlerRequest(message("Is there a tune-up morning event?"), decision, config)


class TestAnswers:
    def _handler(self, now: datetime) -> GroundedAnswer:
        return GroundedAnswer(
            InMemoryRetriever((EVENT,)), ExtractiveGenerator(), min_score=0.1, clock=lambda: now
        )

    def test_an_entry_is_used_through_its_last_day(self) -> None:
        config = bike_config()
        result = self._handler(datetime(2025, 12, 20, 23, 0, tzinfo=UTC)).handle(_request(config))
        assert result.outcome == "reply"
        assert [source.id for source in result.sources] == ["ig-1"]

    def test_an_expired_entry_is_never_used(self) -> None:
        config = bike_config()
        result = self._handler(datetime(2025, 12, 21, 0, 1, tzinfo=UTC)).handle(_request(config))
        assert result.outcome == "hand_off"
        assert "no knowledge entry" in result.reason

    def test_the_day_is_the_organisations(self) -> None:
        # 18:00 UTC on the 20th is already the 21st in Ho Chi Minh City.
        config = dataclasses.replace(
            bike_config(),
            delivery=dataclasses.replace(bike_config().delivery, timezone="Asia/Ho_Chi_Minh"),
        )
        late = datetime(2025, 12, 20, 18, 0, tzinfo=UTC)
        assert self._handler(late).handle(_request(config)).outcome == "hand_off"
        assert self._handler(late).handle(_request(bike_config())).outcome == "reply"

    def test_an_expired_entry_ranked_first_does_not_crowd_out_a_current_one(self) -> None:
        past = KnowledgeEntry(
            "ig-1-past",
            "Past event: tune-up",
            "Past event: the tune-up took place on Saturday 20 December 2025 and is over.",
        )
        retriever = InMemoryRetriever((EVENT, past))
        query = "Is there a tune-up morning event?"
        assert [p.entry.id for p in retriever.search(query, limit=2)] == ["ig-1", "ig-1-past"]
        handler = GroundedAnswer(
            retriever,
            ExtractiveGenerator(),
            min_score=0.1,
            limit=1,
            clock=lambda: datetime(2025, 12, 22, tzinfo=UTC),
        )
        result = handler.handle(_request(bike_config()))
        assert result.outcome == "reply"
        assert [source.id for source in result.sources] == ["ig-1-past"]
