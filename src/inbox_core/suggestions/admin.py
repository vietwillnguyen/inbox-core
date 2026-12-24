"""What an account administrator may do with a waiting suggestion.

The service lets only Chatwoot administrators in; this class is what each console action calls.

* :meth:`SuggestionAdmin.list` and :meth:`SuggestionAdmin.get` read suggestions with their text.
* :meth:`SuggestionAdmin.edit` rewrites a waiting suggestion. The text passes the checks again
  except the one that every fact is in the person's reply: an administrator may add what they know.
* :meth:`SuggestionAdmin.reject` closes it with one of three reasons; the question is then not
  suggested again for 90 days.
* :meth:`SuggestionAdmin.trial` runs the question through the answer step with this entry
  added, a dry run that sends and keeps nothing.
* :meth:`SuggestionAdmin.answers`, :meth:`SuggestionAdmin.remove_answer` and
  :meth:`SuggestionAdmin.used_since` read and take back what a home keeps, when it is an
  :class:`ApprovedAnswerBook`.
* :meth:`SuggestionAdmin.approve` adds it to the home approved answers live in. Until a
  home is built, approving is refused (:class:`inbox_core.suggestions.types.NoHomeError`) and
  nothing changes.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable

from inbox_core.config import ClientConfig
from inbox_core.knowledge import KnowledgeEntry
from inbox_core.store import as_naive_utc
from inbox_core.suggestions.checks import Failed, check_entry, digests_of
from inbox_core.suggestions.types import (
    REJECT_REASONS,
    NoHomeError,
    Status,
    SuggestionActivity,
    SuggestionDraft,
    SuggestionStore,
    SuggestionView,
)

__all__ = [
    "AnswerHome",
    "AnswerNotFoundError",
    "ApprovedAnswer",
    "ApprovedAnswerBook",
    "NotWaitingError",
    "SuggestionAdmin",
    "SuggestionNotFoundError",
    "SuggestionRefusedError",
    "TrialAnswer",
    "TrialUnavailableError",
]

logger = logging.getLogger("inbox_core.suggestions")


class SuggestionNotFoundError(LookupError):
    """No suggestion has this id."""


class TrialUnavailableError(RuntimeError):
    """The service has no way to try an answer."""


class NotWaitingError(RuntimeError):
    """The suggestion was already decided, skipped or is not written yet."""


class AnswerNotFoundError(LookupError):
    """No approved answer has this id."""


class SuggestionRefusedError(ValueError):
    """An edit failed a check. ``rule`` names it; it never holds text."""

    def __init__(self, rule: str) -> None:
        super().__init__(rule)
        self.rule = rule


@dataclass(frozen=True)
class TrialAnswer:
    """What the assistant would reply to the question with the suggested entry added."""

    reply: str = field(repr=False)
    handed_off: bool
    reason: str
    cited: tuple[str, ...]


@runtime_checkable
class AnswerHome(Protocol):
    """Where an approved answer lives and is retrieved from."""

    def add_answer(self, suggestion: SuggestionView, *, by: str) -> None:
        """Make the suggestion's entry live. Raises if it cannot."""
        ...


@dataclass(frozen=True)
class ApprovedAnswer:
    """One approved answer as the console lists it: its question, when approved, how often used.

    ``used`` counts the sent replies that cited it. ``suggestion_id`` is the suggestion it was
    approved from.
    """

    id: int
    suggestion_id: int
    title: str = field(repr=False)
    approved_at: datetime
    used: int
    last_used: datetime | None = None


@runtime_checkable
class ApprovedAnswerBook(Protocol):
    """What a home keeps beyond adding an answer: listing, taking back and counting use."""

    def approved_answers(self) -> Sequence[ApprovedAnswer]:
        """Every live approved answer, the most used first."""
        ...

    def remove_answer(self, answer_id: int, *, by: str) -> bool:
        """Take an answer out of use. False when there is no such live answer."""
        ...

    def used_since(self, since: datetime) -> int:
        """Sent replies since ``since`` that cited an approved answer."""
        ...


class SuggestionAdmin:
    """The administrator's actions over a :class:`SuggestionStore`."""

    def __init__(
        self,
        suggestions: SuggestionStore,
        *,
        config: Callable[[], ClientConfig],
        cipher: object,
        home: AnswerHome | None = None,
        trial: Callable[[str, KnowledgeEntry], TrialAnswer] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._suggestions = suggestions
        self._config = config
        self._cipher = cipher
        self._home = home
        book: object = home
        self._book = book if isinstance(book, ApprovedAnswerBook) else None
        self._trial = trial
        self._clock = clock

    @property
    def can_approve(self) -> bool:
        """Whether approved answers have a home."""
        return self._home is not None

    @property
    def can_remove(self) -> bool:
        """Whether the home lists approved answers and can take one back."""
        return self._book is not None

    def activity(self, since: datetime, until: datetime) -> SuggestionActivity:
        """The Overview's counts: found, closed and waiting, and no text."""
        return self._suggestions.activity(since, until)

    def used_since(self, since: datetime) -> int | None:
        """Sent replies that cited an approved answer since ``since``; None without a home."""
        return None if self._book is None else self._book.used_since(since)

    def answers(self) -> tuple[ApprovedAnswer, ...]:
        """The approved answers in use, or none while there is no home that lists them."""
        return () if self._book is None else tuple(self._book.approved_answers())

    def remove_answer(self, answer_id: int, *, by: str) -> None:
        """Take an approved answer out of use, or raise why not."""
        if self._book is None:
            raise NoHomeError("approved answers have no home yet")
        if not self._book.remove_answer(answer_id, by=by):
            raise AnswerNotFoundError(f"no approved answer id={answer_id}")
        logger.info("approved answer %s: removed by %s", answer_id, by)

    def list(self, status: Status | None = None) -> tuple[SuggestionView, ...]:
        """Suggestions of one status, or of every one an administrator reviews, newest first.

        Waiting ones come most asked first, the order a person reviews them in.
        """
        if status == "waiting":
            return self._suggestions.waiting()
        if status is not None:
            return self._suggestions.list(status)
        return tuple(
            v for v in self._suggestions.list() if v.status in ("waiting", "approved", "rejected")
        )

    def get(self, suggestion_id: int) -> SuggestionView:
        """One suggestion, or :class:`SuggestionNotFoundError`."""
        found = self._suggestions.get(suggestion_id)
        if found is None or found.status in ("candidate", "writing", "skipped"):
            raise SuggestionNotFoundError(f"no suggestion id={suggestion_id}")
        return found

    def _waiting(self, suggestion_id: int) -> SuggestionView:
        found = self.get(suggestion_id)
        if found.status != "waiting":
            raise NotWaitingError(f"suggestion id={suggestion_id} is {found.status}")
        return found

    def edit(
        self, suggestion_id: int, *, title: str, keywords: Sequence[str], answer: str, by: str
    ) -> SuggestionView:
        """Replace a waiting suggestion's text after the checks, or raise why not."""
        self._waiting(suggestion_id)
        draft = SuggestionDraft(
            one_off=False, title=title, keywords=tuple(keywords), answer=answer, language=""
        )
        config = self._config()
        today = (
            as_naive_utc(self._clock()).replace(tzinfo=UTC).astimezone(config.delivery.zone).date()
        )
        try:
            checked = check_entry(
                draft,
                config=config,
                replies=(),
                names=(),
                today=today,
                facts_in_reply=False,
                require_language=False,
            )
        except Failed as failed:
            raise SuggestionRefusedError(failed.rule) from None
        digests = digests_of(self._cipher, checked.title)
        if not self._suggestions.edit(
            suggestion_id,
            title=checked.title,
            keywords=checked.keywords,
            answer=checked.answer,
            expires_on=checked.expires_on,
            question_hash=digests[0] if digests else "",
        ):
            raise NotWaitingError(f"suggestion id={suggestion_id} is no longer waiting")
        logger.info("suggestion %s: edited by %s", suggestion_id, by)
        return self.get(suggestion_id)

    def reject(self, suggestion_id: int, *, reason: str, by: str) -> SuggestionView:
        """Reject a waiting suggestion for one of :data:`REJECT_REASONS`."""
        if reason not in REJECT_REASONS:
            raise ValueError("reason must be one of " + ", ".join(REJECT_REASONS))
        self._waiting(suggestion_id)
        now = as_naive_utc(self._clock())
        if not self._suggestions.decide(suggestion_id, "rejected", by=by, now=now, reason=reason):
            raise NotWaitingError(f"suggestion id={suggestion_id} is no longer waiting")
        logger.info("suggestion %s: rejected (%s) by %s", suggestion_id, reason, by)
        return self.get(suggestion_id)

    def approve(self, suggestion_id: int, *, by: str) -> SuggestionView:
        """Approve a waiting suggestion into its home. Refused while there is no home."""
        found = self._waiting(suggestion_id)
        if self._home is None:
            raise NoHomeError("approved answers have no home yet")
        self._home.add_answer(found, by=by)
        now = as_naive_utc(self._clock())
        if not self._suggestions.decide(suggestion_id, "approved", by=by, now=now):
            raise NotWaitingError(f"suggestion id={suggestion_id} is no longer waiting")
        logger.info("suggestion %s: approved by %s", suggestion_id, by)
        return self.get(suggestion_id)

    def trial(self, suggestion_id: int) -> TrialAnswer:
        """The dry run: the suggestion's own question, answered with its entry added."""
        found = self._waiting(suggestion_id)
        if self._trial is None:
            raise TrialUnavailableError("this service cannot try an answer")
        entry = KnowledgeEntry(
            f"suggestion-{found.id}", found.title or "", found.answer or "", found.keywords
        )
        return self._trial(found.title or "", entry)
