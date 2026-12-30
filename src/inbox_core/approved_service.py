"""What an administrator does with approved answers, and the checks before each save.

:class:`ApprovedAnswers` is the home approved suggestions live in
(:class:`inbox_core.suggestions.admin.AnswerHome`) and the place an administrator adds, edits,
removes, keeps and restores answers by hand. Every change is one new version of the set
(:mod:`inbox_core.approved_answers`), saved only after the checks below, and then run by this
worker at once; every other worker runs it with its next message
(:class:`inbox_core.knowledge.live.LiveKnowledge`).

**The checks before a save**, each naming the rule it failed and never any text:

``length``, ``names``, ``secret``
    The suggestion checks (:func:`inbox_core.suggestions.checks.check_entry`) for an answer
    written by hand, and the knowledge gate (:mod:`inbox_core.knowledge.gate`) over every
    approved answer on each save, as the client's rules are now.
``hand_written_title``
    No approved answer has the title of a hand-written one, so what the client wrote down is never
    shadowed. An approved answer with another approved answer's title is refused too (``title``).
    The one title an answer may reuse is that of the hand-written entry it is the console's
    version of.
``too_large``
    For a client that answers from the whole knowledge, the knowledge with the change must fit
    ``knowledge.whole_max_tokens``.
``known_question``
    The client's known questions (``smoke_checks``) are asked with the change, and a save that
    makes one fail that passed before is refused.

**The organisation's own file.** The hand-written answers are read from the repository and the
service writes nothing there. An administrator may still edit or remove one in the console
(:meth:`ApprovedAnswers.edit_file`, :meth:`ApprovedAnswers.hide_file`): that is saved as an
approved answer that names the file's entry (:attr:`ApprovedAnswer.replaces`), passes the checks
below, and is used in the file entry's place until :meth:`ApprovedAnswers.use_file` drops it.
If the file's own text for the entry changes later the console's version stays in use and
:attr:`FileAnswerRow.newer_in_file` says so; if the file drops the entry the console's version is
an ordinary answer.

**Expiry.** An answer that names a date expires after it (:attr:`ApprovedAnswer.expires`) and is
never used from the next day on, as a synced entry's expiry is.

**Stale answers.** An answer no reply cited, and nobody kept, for 90 days is listed
(:meth:`ApprovedAnswers.overview`) for an administrator to keep or remove.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

from inbox_core.approved_answers import (
    ID_PREFIX,
    STALE_AFTER_DAYS,
    AnswersConflict,
    AnswersRejected,
    AnswersSource,
    AnswersVersion,
    ApprovedAnswer,
    SqlAlchemyApprovedAnswers,
    entry_digest,
    overrides,
    to_markdown,
)
from inbox_core.config import ClientConfig, ConfigError
from inbox_core.knowledge import KnowledgeEntry, WholeKnowledge, fold
from inbox_core.knowledge.gate import GateError
from inbox_core.knowledge.gate import check as gate_check
from inbox_core.knowledge.live import LiveKnowledge, layered
from inbox_core.store import as_naive_utc
from inbox_core.suggestions.admin import SuggestionRefusedError
from inbox_core.suggestions.checks import Failed, check_entry
from inbox_core.suggestions.types import SuggestionDraft, SuggestionView

__all__ = [
    "ANSWER_RULES",
    "AnswerNotFoundError",
    "AnswerRefusedError",
    "AnswerRow",
    "ApprovedAnswers",
    "FileAnswerRow",
    "Overview",
]

logger = logging.getLogger("inbox_core.knowledge")

ANSWER_RULES = {
    "length": "A title, keywords or an answer is too short or too long",
    "language": "The language is not one the client lists",
    "names": "A title or keyword names a person",
    "secret": "The answer holds something the knowledge gate refuses",
    "hand_written_title": "A hand-written answer already has this title",
    "title": "Another approved answer already has this title",
    "too_large": "The knowledge would be over the whole-knowledge size limit",
    "known_question": "A known question would no longer be answered as it must be",
    "gate": "The knowledge gate cannot run as configured",
    "busy": "Other changes were saved at the same moment; try again",
}
"""What each rule means, for the console to say beside its code."""


def _title_key(title: str) -> str:
    """A title as compared for equality: no case, accents or repeated spaces."""
    return " ".join(fold(title).split())


_SAVE_ATTEMPTS = 5
_USE_KEPT_DAYS = 400
"""How long use rows are kept: far more than the 90 days they are read for."""

KnownQuestions = Callable[
    [ClientConfig, Sequence[KnowledgeEntry], Mapping[str, str]], Sequence[str]
]
"""Asks the client's known questions with these approved entries and the hand-written entries
they replace (:func:`layered`'s mapping); returns what each failed."""


class AnswerRefusedError(SuggestionRefusedError):
    """A change failed a check before saving. ``rule`` is a key of :data:`ANSWER_RULES`."""


class AnswerNotFoundError(LookupError):
    """No approved answer has this id."""


@dataclass(frozen=True)
class AnswerRow:
    """One answer as the console lists it, with how it has been used."""

    answer: ApprovedAnswer
    last_cited: datetime | None
    cited: int
    """Sent replies that cited it in the last :data:`STALE_AFTER_DAYS` days."""
    unused_days: int
    stale: bool
    expired: bool
    file_entry: str | None = None
    """The hand-written entry this is the console's version of, while the file still has it."""


@dataclass(frozen=True)
class FileAnswerRow:
    """One hand-written answer of the organisation's file, and what the console did with it.

    ``state`` is ``file`` (used as written), ``edited`` (``answer`` is used in its place) or
    ``removed`` (``answer`` records the removal and the entry is not used).
    """

    entry: KnowledgeEntry
    answer: ApprovedAnswer | None
    state: str
    newer_in_file: bool
    """The file's text changed since the console took the entry over."""
    expired: bool


@dataclass(frozen=True)
class Overview:
    """The approved answers, newest version first in the history, with the stale ones marked."""

    version: int
    rows: tuple[AnswerRow, ...]
    cited_7_days: int


class ApprovedAnswers:
    """The administrator's actions over the versions of the approved answers."""

    def __init__(
        self,
        versions: SqlAlchemyApprovedAnswers,
        live: LiveKnowledge,
        *,
        config: Callable[[], ClientConfig],
        known_questions: KnownQuestions | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._versions = versions
        self._live = live
        self._config = config
        self._known = known_questions
        self._clock = clock

    # ---- reading ---------------------------------------------------------------------

    def current(self) -> AnswersVersion | None:
        """The newest version, or None before any answer was approved."""
        return self._versions.current()

    def answers(self) -> tuple[ApprovedAnswer, ...]:
        """The newest version's answers."""
        found = self._versions.current()
        return found.answers if found else ()

    def history(self, limit: int = 200) -> tuple[AnswersVersion, ...]:
        """The versions newest first."""
        return self._versions.history(limit)

    def version(self, number: int) -> AnswersVersion | None:
        """One version, or None."""
        return self._versions.get(number)

    def export(self, number: int | None = None) -> str | None:
        """A version's answers (the newest by default) as Markdown; None for an unknown version."""
        found = self._versions.current() if number is None else self._versions.get(number)
        if found is None:
            return None if number is not None else to_markdown(())
        urls = {e.id: e.url for e in self._live.hand_written if e.url}
        return to_markdown(found.answers, urls)

    def _today(self) -> date:
        zone = self._config().delivery.zone
        return self._clock().astimezone(zone).date()

    def overview(self) -> Overview:
        """Each answer with when a reply last cited it, and whether it is stale or expired."""
        found = self._versions.current()
        now = self._clock()
        uses = self._versions.last_uses()
        cited = self._versions.last_citations()
        counts = self._versions.citation_counts(now - timedelta(days=STALE_AFTER_DAYS))
        today = self._today()
        rows = []
        file_ids = {entry.id for entry in self._live.hand_written}
        for answer in found.answers if found else ():
            if answer.hidden:
                continue
            last = max(filter(None, (uses.get(answer.id), answer.at)))
            unused = max(0, (now - last).days)
            rows.append(
                AnswerRow(
                    answer=answer,
                    last_cited=cited.get(answer.id),
                    cited=counts.get(answer.id, 0),
                    unused_days=unused,
                    stale=unused >= STALE_AFTER_DAYS,
                    expired=answer.expires is not None and today > answer.expires,
                    file_entry=answer.replaces if answer.replaces in file_ids else None,
                )
            )
        # Use rows are read for 90 days; older ones only take room.
        self._versions.prune_uses(now - timedelta(days=_USE_KEPT_DAYS))
        return Overview(
            found.number if found else 0,
            tuple(rows),
            self._versions.citations_since(now - timedelta(days=7)),
        )

    def file_answers(self) -> tuple[FileAnswerRow, ...]:
        """The organisation's file answers in file order, each with what the console did to it."""
        found = self._versions.current()
        taken = {a.replaces: a for a in found.answers if a.replaces} if found else {}
        today = self._today()
        rows = []
        for entry in self._live.hand_written:
            answer = taken.get(entry.id)
            used = answer.expires if answer is not None and not answer.hidden else entry.expires
            state = "file" if answer is None else "removed" if answer.hidden else "edited"
            rows.append(
                FileAnswerRow(
                    entry=entry,
                    answer=answer,
                    state=state,
                    newer_in_file=answer is not None and answer.file_digest != entry_digest(entry),
                    expired=used is not None and today > used,
                )
            )
        return tuple(rows)

    def cited_since(self, since: datetime) -> int:
        """How many sent replies cited an approved answer from ``since`` on."""
        return self._versions.citations_since(since)

    # ---- changing --------------------------------------------------------------------

    def _check(
        self,
        answers: Sequence[ApprovedAnswer],
        *,
        before: Sequence[ApprovedAnswer],
        checked: Sequence[str],
    ) -> None:
        """Raise :class:`AnswerRefusedError` unless ``answers`` may become the next version.

        ``checked`` names the answers this change adds or edits: only they can clash by title.
        """
        config = self._config()
        entries, replaced = overrides(answers)
        titles = {e.id: _title_key(e.title) for e in self._live.hand_written}
        owners: dict[str, list[str]] = {}
        for answer in answers:
            if answer.hidden:
                continue
            key = _title_key(answer.title)
            # The one hand-written title an answer may hold is that of the entry it is the
            # console's version of.
            if answer.id in checked and any(
                key == other and file_id != answer.replaces for file_id, other in titles.items()
            ):
                raise AnswerRefusedError("hand_written_title")
            owners.setdefault(key, []).append(answer.id)
        if any(len(ids) > 1 and not set(ids).isdisjoint(checked) for ids in owners.values()):
            raise AnswerRefusedError("title")
        try:
            findings = gate_check(entries, {e.id: "approved" for e in entries}, config.knowledge)
        except GateError:
            raise AnswerRefusedError("gate") from None
        if findings:
            raise AnswerRefusedError("secret")
        if config.knowledge.answering == "whole":
            whole = WholeKnowledge(
                layered(self._live.hand_written, entries, self._live.synced, replaced)
            )
            try:
                config.knowledge.check_whole_knowledge(whole.tokens)
            except ConfigError:
                raise AnswerRefusedError("too_large") from None
        if self._known is not None and config.smoke_checks:
            failed = set(self._known(config, entries, replaced))
            if failed and not failed <= set(self._known(config, *overrides(before))):
                raise AnswerRefusedError("known_question")

    def _apply(
        self,
        change: Callable[[list[ApprovedAnswer], int], tuple[list[ApprovedAnswer], int, list[str]]],
        *,
        source: AnswersSource,
        by: str,
        note: str,
        check: bool = True,
    ) -> AnswersVersion:
        """Save ``change`` of the newest version as the next one, again if another save won.

        ``check`` is False for a removal, which only narrows what the assistant says and so
        must never be refused by a rule that changed or a question a model missed once.
        """
        for _ in range(_SAVE_ATTEMPTS):
            found = self._versions.current()
            base = found.number if found else 0
            before = list(found.answers) if found else []
            answers, next_id, checked = change(list(before), found.next_id if found else 1)
            if found is not None and answers == before:
                return found
            if check:
                self._check(answers, before=before, checked=checked)
            try:
                saved = self._versions.save(
                    answers, base=base, next_id=next_id, author=by, note=note, source=source
                )
            except AnswersConflict:
                continue
            except AnswersRejected:
                raise AnswerRefusedError("length") from None
            self._live.catch_up()
            logger.info(
                "approved answers version %d saved by %s (%s, %d changed)",
                saved.number,
                by,
                source,
                len(saved.changed),
            )
            return saved
        raise AnswerRefusedError("busy")

    def add_answer(self, suggestion: SuggestionView, *, by: str) -> None:
        """Make a suggestion's entry live (the :class:`AnswerHome` the suggestion admin uses).

        Approving the same suggestion again adds nothing, so a retry after a failure is safe.
        """
        title, keywords, text = suggestion.title or "", suggestion.keywords, suggestion.answer or ""
        expires = suggestion.expires_on
        now = self._clock()

        def change(
            answers: list[ApprovedAnswer], next_id: int
        ) -> tuple[list[ApprovedAnswer], int, list[str]]:
            if any(a.suggestion == suggestion.id for a in answers):
                return answers, next_id, []
            answer = ApprovedAnswer(
                f"{ID_PREFIX}{next_id}",
                title,
                tuple(keywords),
                text,
                expires,
                by,
                now,
                suggestion.id,
            )
            return [*answers, answer], next_id + 1, [answer.id]

        self._apply(change, source="approve", by=by, note=f"approved suggestion {suggestion.id}")

    def _cleaned(
        self,
        title: str,
        keywords: Sequence[str],
        text: str,
        expires: date | None,
        *,
        file_entry: KnowledgeEntry | None = None,
    ) -> tuple[str, tuple[str, ...], str, date | None]:
        """The text after the suggestion checks; an expiry the administrator gave wins.

        A title or keywords left as the file entry has them are not checked for names again: they
        are live already, and the name check, made for questions a person asked, refuses a title
        such as "Opening hours" that a file may hold.
        """
        title_kept = file_entry is not None and title == file_entry.title
        keywords_kept = file_entry is not None and tuple(keywords) == file_entry.keywords
        draft = SuggestionDraft(
            one_off=False,
            title="Do you have a placeholder?" if title_kept else title,
            keywords=("placeholder",) if keywords_kept else tuple(keywords),
            answer=text,
            language="",
        )
        try:
            checked = check_entry(
                draft,
                config=self._config(),
                replies=(),
                names=(),
                today=self._today(),
                facts_in_reply=False,
                require_language=False,
            )
        except Failed as failed:
            raise AnswerRefusedError(failed.rule) from None
        return (
            title if title_kept else checked.title,
            tuple(keywords) if keywords_kept else checked.keywords,
            checked.answer,
            expires or checked.expires_on,
        )

    def add(
        self,
        *,
        title: str,
        keywords: Sequence[str],
        text: str,
        expires: date | None,
        by: str,
    ) -> ApprovedAnswer:
        """Add an answer written by hand."""
        clean = self._cleaned(title, keywords, text, expires)
        now = self._clock()
        made: list[ApprovedAnswer] = []

        def change(
            answers: list[ApprovedAnswer], next_id: int
        ) -> tuple[list[ApprovedAnswer], int, list[str]]:
            made.clear()
            answer = ApprovedAnswer(
                f"{ID_PREFIX}{next_id}", clean[0], clean[1], clean[2], clean[3], by, now, None
            )
            made.append(answer)
            return [*answers, answer], next_id + 1, [answer.id]

        self._apply(change, source="manual", by=by, note="added by hand")
        return made[-1]

    def edit(
        self,
        answer_id: str,
        *,
        title: str,
        keywords: Sequence[str],
        text: str,
        expires: date | None,
        by: str,
    ) -> ApprovedAnswer:
        """Rewrite an approved answer; the text passes the checks again."""
        clean = self._cleaned(title, keywords, text, expires)
        now = self._clock()

        def change(
            answers: list[ApprovedAnswer], next_id: int
        ) -> tuple[list[ApprovedAnswer], int, list[str]]:
            for index, answer in enumerate(answers):
                if answer.id == answer_id and not answer.hidden:
                    answers[index] = replace(
                        answer,
                        title=clean[0],
                        keywords=clean[1],
                        text=clean[2],
                        expires=clean[3],
                        by=by,
                        at=now,
                    )
                    return answers, next_id, [answer_id]
            raise AnswerNotFoundError(answer_id)

        saved = self._apply(change, source="manual", by=by, note=f"edited {answer_id}")
        return next(a for a in saved.answers if a.id == answer_id)

    def remove(self, answer_id: str, *, by: str) -> None:
        """Remove an approved answer from the next version on; the version before keeps it."""

        def change(
            answers: list[ApprovedAnswer], next_id: int
        ) -> tuple[list[ApprovedAnswer], int, list[str]]:
            kept = [a for a in answers if a.id != answer_id]
            if len(kept) == len(answers):
                raise AnswerNotFoundError(answer_id)
            return kept, next_id, []

        self._apply(change, source="manual", by=by, note=f"removed {answer_id}", check=False)

    def file_entry(self, file_id: str) -> KnowledgeEntry:
        """The file's entry with this id; raises :class:`AnswerNotFoundError` when it has none."""
        for entry in self._live.hand_written:
            if entry.id == file_id:
                return entry
        raise AnswerNotFoundError(file_id)

    def edit_file(
        self,
        file_id: str,
        *,
        title: str,
        keywords: Sequence[str],
        text: str,
        expires: date | None,
        by: str,
    ) -> ApprovedAnswer:
        """Save the console's version of a hand-written answer, used in the file entry's place.

        The text passes the checks of any answer. Saving again changes the console's version and
        counts the file's text as read now.
        """
        entry = self.file_entry(file_id)
        clean = self._cleaned(title, keywords, text, expires, file_entry=entry)
        now = self._clock()
        digest = entry_digest(entry)
        made: list[ApprovedAnswer] = []

        def change(
            answers: list[ApprovedAnswer], next_id: int
        ) -> tuple[list[ApprovedAnswer], int, list[str]]:
            made.clear()
            for index, answer in enumerate(answers):
                if answer.replaces == file_id:
                    made.append(
                        ApprovedAnswer(
                            answer.id, *clean[:3], clean[3], by, now, None, file_id, False, digest
                        )
                    )
                    answers[index] = made[-1]
                    return answers, next_id, [answer.id]
            made.append(
                ApprovedAnswer(
                    f"{ID_PREFIX}{next_id}",
                    *clean[:3],
                    clean[3],
                    by,
                    now,
                    None,
                    file_id,
                    False,
                    digest,
                )
            )
            return [*answers, made[-1]], next_id + 1, [made[-1].id]

        self._apply(change, source="manual", by=by, note=f"edited {file_id} from the file")
        return made[-1]

    def hide_file(self, file_id: str, *, by: str) -> ApprovedAnswer:
        """Leave a hand-written answer out of what the assistant reads, keeping a record of it.

        It passes the whole-knowledge size limit and the known questions like any change.
        """
        entry = self.file_entry(file_id)
        now = self._clock()
        digest = entry_digest(entry)
        made: list[ApprovedAnswer] = []

        def change(
            answers: list[ApprovedAnswer], next_id: int
        ) -> tuple[list[ApprovedAnswer], int, list[str]]:
            made.clear()
            for index, answer in enumerate(answers):
                if answer.replaces == file_id:
                    if answer.hidden:
                        made.append(answer)
                        return answers, next_id, []
                    answers[index] = self._tombstone(answer.id, entry, by, now, digest)
                    made.append(answers[index])
                    return answers, next_id, [answer.id]
            made.append(self._tombstone(f"{ID_PREFIX}{next_id}", entry, by, now, digest))
            return [*answers, made[-1]], next_id + 1, [made[-1].id]

        self._apply(change, source="manual", by=by, note=f"removed {file_id} from the file")
        return made[-1]

    @staticmethod
    def _tombstone(
        answer_id: str, entry: KnowledgeEntry, by: str, at: datetime, digest: str
    ) -> ApprovedAnswer:
        return ApprovedAnswer(
            answer_id, entry.title, entry.keywords, entry.text, entry.expires, by, at, None,
            entry.id, True, digest,
        )  # fmt: skip

    def use_file(self, file_id: str, *, by: str) -> None:
        """Drop the console's version of a hand-written answer, so the file's is used again.

        Raises :class:`AnswerNotFoundError` when the file no longer has the entry: the console's
        version is then an ordinary answer and stays.
        """
        self.file_entry(file_id)

        def change(
            answers: list[ApprovedAnswer], next_id: int
        ) -> tuple[list[ApprovedAnswer], int, list[str]]:
            kept = [a for a in answers if a.replaces != file_id]
            if len(kept) == len(answers):
                raise AnswerNotFoundError(file_id)
            return kept, next_id, []

        self._apply(change, source="manual", by=by, note=f"used the file's {file_id}", check=False)

    def keep(self, answer_id: str, *, by: str) -> None:
        """Say an unused answer stays: the 90 days start again. Saves no version."""
        if not any(a.id == answer_id for a in self.answers()):
            raise AnswerNotFoundError(answer_id)
        self._versions.record_uses([answer_id], kind="kept")
        logger.info("approved answer %s kept by %s", answer_id, by)

    def restore(self, number: int, *, by: str) -> AnswersVersion:
        """Save an earlier version's answers again as a new version."""
        old = self._versions.get(number)
        if old is None:
            raise AnswerNotFoundError(f"version {number}")

        def change(
            answers: list[ApprovedAnswer], next_id: int
        ) -> tuple[list[ApprovedAnswer], int, list[str]]:
            # An answer that comes back in a form it does not have now is checked again as the
            # client's rules are now; ids already used stay used, so an answer removed since is
            # never given to another.
            top = max([next_id, old.next_id])
            now = {a.id: a for a in answers}
            return list(old.answers), top, [a.id for a in old.answers if now.get(a.id) != a]

        return self._apply(change, source="restore", by=by, note=f"restored version {number}")

    # ---- use -------------------------------------------------------------------------

    def record_citations(self, source_ids: Sequence[str]) -> None:
        """Note that a sent reply cited these entries; only approved answers are kept."""
        known = {entry.id for entry in self._live.entries if entry.id.startswith(ID_PREFIX)}
        used = [item for item in source_ids if item in known]
        if used:
            self._versions.record_uses(used, kind="cited")

    def as_data(self, row: AnswerRow) -> dict[str, Any]:
        """One row as plain data."""
        answer = row.answer
        return {
            "id": answer.id,
            "title": answer.title,
            "keywords": list(answer.keywords),
            "answer": answer.text,
            "expires_on": answer.expires.isoformat() if answer.expires else None,
            "by": answer.by,
            "at": as_naive_utc(answer.at).replace(tzinfo=UTC).isoformat(),
            "suggestion": answer.suggestion,
            "last_cited": row.last_cited.isoformat() if row.last_cited else None,
            "cited": row.cited,
            "unused_days": row.unused_days,
            "stale": row.stale,
            "expired": row.expired,
            "file_entry": row.file_entry,
        }

    def file_data(self, row: FileAnswerRow) -> dict[str, Any]:
        """One file answer as plain data: the file's own text, and the console's version if any."""
        entry, answer = row.entry, row.answer
        shown = answer if answer is not None and not answer.hidden else None
        expires = shown.expires if shown else entry.expires
        return {
            "id": entry.id,
            "state": row.state,
            "title": shown.title if shown else entry.title,
            "keywords": list(shown.keywords if shown else entry.keywords),
            "answer": shown.text if shown else entry.text,
            "expires_on": expires.isoformat() if expires else None,
            "file_title": entry.title,
            "file_answer": entry.text,
            "edited_by": answer.by if answer else None,
            "edited_at": as_naive_utc(answer.at).replace(tzinfo=UTC).isoformat()
            if answer
            else None,
            "newer_in_file": row.newer_in_file,
            "expired": row.expired,
        }
