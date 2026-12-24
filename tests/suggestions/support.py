"""Builders shared by the suggestion tests. Made-up people, questions and prices only."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from inbox_core.suggestions import (
    EvidenceUnavailable,
    PersonWords,
    SuggestionDraft,
    SuggestionRequest,
    SuggestionUnavailable,
)
from tests.test_store import Clock, build

START = datetime(2026, 5, 1, 9, 0, tzinfo=UTC)

ASKED = "Do you rent out cargo bikes for a weekend?"
REPLY = "Yes, we rent cargo bikes for a weekend at 40 dollars a day, bookable at the workshop."
DRAFT_TEXT = "Thanks for asking. We open Tuesday to Saturday, 9am to 6pm."
EDITED_TEXT = "We open Tuesday to Saturday, 9am to 6pm, and the workshop closes on public holidays."


def sql_or_memory(kind: str, tmp_path: Path, clock: Clock) -> Any:
    """The store for one of the two implementations, with a cipher."""
    return build(kind, tmp_path, clock)


def after(clock: Clock, hours: float) -> None:
    """Move the test clock forward."""
    clock.now = clock.now + timedelta(hours=hours)


@dataclass
class FakeSuggester:
    """Answers with a fixed draft, or raises; counts calls and keeps the last request."""

    draft: SuggestionDraft = field(
        default_factory=lambda: SuggestionDraft(
            one_off=False,
            title="Do you rent out cargo bikes?",
            keywords=("cargo", "rent", "weekend"),
            answer="Yes, cargo bikes can be rented for a weekend at 40 dollars a day.",
            language="en",
        )
    )
    fail: bool = False
    calls: int = 0
    last: SuggestionRequest | None = None

    def suggest(self, request: SuggestionRequest) -> SuggestionDraft:
        self.calls += 1
        self.last = request
        if self.fail:
            raise SuggestionUnavailable("down")
        return self.draft


@dataclass
class FakeEvidence:
    """The people's words after a message, as Chatwoot's history would give them."""

    replies: tuple[str, ...] = (REPLY,)
    names: tuple[str, ...] = ("Visitor Example", "Agent Example")
    unavailable: bool = False
    asked: list[tuple[str, str | None]] = field(default_factory=list)

    def person_words(self, thread_key: str, *, after_message: str | None) -> PersonWords:
        self.asked.append((thread_key, after_message))
        if self.unavailable:
            raise EvidenceUnavailable("history")
        return PersonWords(replies=self.replies, names=self.names)


def draft_of(**changes: Any) -> SuggestionDraft:
    """A valid draft with ``changes`` applied."""
    return replace(FakeSuggester().draft, **changes)


def words(*texts: Sequence[str] | str) -> tuple[str, ...]:
    """Flatten texts into a tuple."""
    out: list[str] = []
    for text in texts:
        out.extend([text] if isinstance(text, str) else text)
    return tuple(out)


@dataclass
class FakeAnswerBook:
    """A stand-in for the home of approved answers: keeps them in a list, counts nothing itself.

    The real home is another change; this holds only what the console reads and acts on.
    ``uses`` maps an approved answer's id to the sent replies that cited it.
    """

    clock: Any = field(default=lambda: START)
    answers: list[Any] = field(default_factory=list)
    uses: dict[int, int] = field(default_factory=dict)
    used_total: int = 0

    def add_answer(self, suggestion: Any, *, by: str) -> None:
        from inbox_core.suggestions import ApprovedAnswer

        number = len(self.answers) + 1
        self.answers.append(
            ApprovedAnswer(
                id=number,
                suggestion_id=suggestion.id,
                title=suggestion.title or "",
                approved_at=self.clock().replace(tzinfo=None),
                used=self.uses.get(number, 0),
            )
        )

    def approved_answers(self) -> Sequence[Any]:
        return tuple(self.answers)

    def remove_answer(self, answer_id: int, *, by: str) -> bool:
        kept = [a for a in self.answers if a.id != answer_id]
        found = len(kept) != len(self.answers)
        self.answers = kept
        return found

    def used_since(self, since: datetime) -> int:
        return self.used_total
