"""Approved answers as numbered versions, kept in the service's own database.

An administrator approves a suggested answer (:mod:`inbox_core.suggestions`) or adds one by hand,
and the assistant answers from it seconds later, with no pull request, deploy or restart.
Like the settings versions (:mod:`inbox_core.settings_versions`), a version is the whole set of
approved answers at one moment, saved with who saved it, when, a short note and the ids it
changed; a version is never edited, a change is a new version, and a restore is a new version
holding an older set.

**Two writers on one base.** The version number is the table's primary key, so two saves from
one base cannot both succeed: the later one raises :class:`AnswersConflict`.
:class:`ApprovedAnswers` (:mod:`inbox_core.approved_service`) reads the newest version again and
applies its change to that, so two administrators approving at once keep both.

**Uses.** A reply that cited an approved answer, and an administrator keeping an unused one, are
rows of ids and times (``inbox_approved_answer_uses``). The answers no reply cited for
:data:`STALE_AFTER_DAYS` days, and that nobody kept in that time, are the ones to keep or remove.

An answer holds only what the knowledge gate and the other checks accepted before it was saved;
its text is what the assistant may say to a visitor, so unlike a waiting suggestion it is not
encrypted, as the knowledge file is not.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import Any, Literal

from sqlalchemy import Engine, delete, func, insert, select
from sqlalchemy.exc import IntegrityError

from inbox_core.knowledge import KnowledgeEntry
from inbox_core.knowledge.sync import render
from inbox_core.store import as_naive_utc
from inbox_core.store.sqlalchemy import approved_answer_uses, approved_answer_versions

__all__ = [
    "ID_PREFIX",
    "MAX_BYTES",
    "MAX_NOTE",
    "STALE_AFTER_DAYS",
    "AnswersConflict",
    "AnswersRejected",
    "AnswersSource",
    "AnswersVersion",
    "ApprovedAnswer",
    "SqlAlchemyApprovedAnswers",
    "entry_digest",
    "overrides",
    "to_markdown",
]

ID_PREFIX = "approved-"
"""Every approved answer's id starts with this, then its number."""

STALE_AFTER_DAYS = 90
"""How long an answer may go uncited and unkept before an administrator is asked."""

MAX_NOTE = 400
"""The longest note on a version, in characters."""

MAX_BYTES = 1_048_576
"""The largest a version's answers may be as JSON: far above any real set of short answers."""

AnswersSource = Literal["approve", "manual", "restore"]
"""Where a version came from: a suggestion approved, a hand change, or an earlier version again."""

_EXPORT_HEADER = """\
# Approved answers

Exported from the assistant's approved answers, the ones an administrator approved or wrote in
the console. To keep one in the repository's own answers file, copy its section there and remove
it in the console. An answer edited here from the organisation's file has that file entry's id,
so its section replaces the file's.
"""


class AnswersRejected(ValueError):  # noqa: N818 - the established name for a refused input
    """A set of answers cannot be saved as a version. ``problems`` never quote a text."""

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = tuple(problems)
        super().__init__("; ".join(self.problems))


class AnswersConflict(Exception):  # noqa: N818 - the established name for a refused save
    """A save named a base that is no longer the newest version. ``current`` is the newest."""

    def __init__(self, base: int, current: int) -> None:
        super().__init__(f"version {current} exists; the save was made from version {base}")
        self.base = base
        self.current = current


@dataclass(frozen=True)
class ApprovedAnswer:
    """One approved answer: what the assistant may say, and where it came from.

    ``suggestion`` is the id of the suggestion it was approved from, None for one written by hand;
    saving the same suggestion twice therefore adds one answer. ``expires`` is the last day the
    answer is true, in the organisation's time zone.

    ``replaces`` is the id of an entry of the organisation's own answers file that this answer
    is the console's version of: it is used in that entry's place, and while the file has no
    such entry it is an ordinary answer. ``hidden`` says the console removed that file entry:
    the answer then holds a copy of the file's entry for the record and is never used itself.
    ``file_digest`` is :func:`entry_digest` of the file's entry when the console took it over,
    so a later change of the file's text can be told.
    """

    id: str
    title: str
    keywords: tuple[str, ...]
    text: str
    expires: date | None
    by: str
    at: datetime
    suggestion: int | None = None
    replaces: str | None = None
    hidden: bool = False
    file_digest: str = ""

    def entry(self) -> KnowledgeEntry:
        """The knowledge entry the assistant answers from."""
        return KnowledgeEntry(self.id, self.title, self.text, self.keywords, None, self.expires)

    def as_json(self) -> dict[str, Any]:
        """Plain data, as the table keeps it."""
        extra: dict[str, Any] = {}
        if self.replaces is not None:
            extra = {
                "replaces": self.replaces,
                "hidden": self.hidden,
                "file_digest": self.file_digest,
            }
        return {
            **extra,
            "id": self.id,
            "title": self.title,
            "keywords": list(self.keywords),
            "text": self.text,
            "expires": self.expires.isoformat() if self.expires else None,
            "by": self.by,
            "at": as_naive_utc(self.at).isoformat(),
            "suggestion": self.suggestion,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ApprovedAnswer:
        """The answer a table row's data describes."""
        expires = data.get("expires")
        return cls(
            id=str(data["id"]),
            title=str(data["title"]),
            keywords=tuple(str(word) for word in data.get("keywords", ())),
            text=str(data["text"]),
            expires=date.fromisoformat(expires) if expires else None,
            by=str(data.get("by", "")),
            at=datetime.fromisoformat(str(data["at"])).replace(tzinfo=UTC),
            suggestion=data.get("suggestion"),
            replaces=data.get("replaces"),
            hidden=bool(data.get("hidden", False)),
            file_digest=str(data.get("file_digest", "")),
        )


@dataclass(frozen=True)
class AnswersVersion:
    """The approved answers at one version."""

    number: int
    answers: tuple[ApprovedAnswer, ...]
    next_id: int
    author: str
    created_at: datetime
    note: str
    source: AnswersSource
    changed: tuple[str, ...]


def entry_digest(entry: KnowledgeEntry) -> str:
    """A fingerprint of what a file entry says, to tell that the file's text changed later."""
    parts = (entry.title, "\x1f".join(entry.keywords), entry.text, str(entry.expires or ""))
    return hashlib.sha256("\x1e".join(parts).encode("utf-8")).hexdigest()[:16]


def overrides(
    answers: Sequence[ApprovedAnswer],
) -> tuple[list[KnowledgeEntry], dict[str, str]]:
    """The entries the approved layer holds, and which file entries they replace or hide.

    The mapping is a file entry's id to the id of the console's version that is used in its
    place, or to ``""`` when the console removed it. A hidden answer is never an entry.
    """
    entries = [answer.entry() for answer in answers if not answer.hidden]
    replaced = {
        answer.replaces: "" if answer.hidden else answer.id
        for answer in answers
        if answer.replaces is not None
    }
    return entries, replaced


def to_markdown(answers: Sequence[ApprovedAnswer], urls: Mapping[str, str] | None = None) -> str:
    """The answers as a knowledge file of ``## <id> <title>`` sections, read back to check it.

    The same format the hand-written answers file uses, so an answer can be moved there. A
    console version of a file entry carries that entry's id, so its section takes the file's
    place, with the file entry's ``urls`` entry as its ``URL:`` line so copying it back loses
    nothing; the file entries the console removed are named in the header, which a reader skips.
    """
    entries = [
        replace(answer.entry(), id=answer.replaces, url=(urls or {}).get(answer.replaces))
        if answer.replaces
        else answer.entry()
        for answer in answers
        if not answer.hidden
    ]
    gone = [answer.replaces for answer in answers if answer.hidden and answer.replaces]
    header = _EXPORT_HEADER
    if gone:
        header += "\nRemoved in the console, still in the file: " + ", ".join(sorted(gone)) + ".\n"
    return render(entries, header=header)


class SqlAlchemyApprovedAnswers:
    """Versions of the approved answers and their uses, each call in its own transaction."""

    def __init__(
        self, engine: Engine, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._engine = engine
        self._clock = clock

    @staticmethod
    def _row(row: Any) -> AnswersVersion:
        return AnswersVersion(
            number=row.version,
            answers=tuple(ApprovedAnswer.from_json(item) for item in row.answers),
            next_id=row.next_id,
            author=row.author,
            created_at=row.created_at.replace(tzinfo=UTC),
            note=row.note,
            source=row.source,
            changed=tuple(row.changed),
        )

    def latest_number(self) -> int:
        """The newest version's number, 0 when there is none. One cheap read per message."""
        with self._engine.connect() as connection:
            found = connection.execute(
                select(func.max(approved_answer_versions.c.version))
            ).scalar()
        return int(found or 0)

    def get(self, number: int) -> AnswersVersion | None:
        """One version, or None."""
        with self._engine.connect() as connection:
            row = connection.execute(
                select(approved_answer_versions).where(approved_answer_versions.c.version == number)
            ).first()
        return self._row(row) if row is not None else None

    def current(self) -> AnswersVersion | None:
        """The newest version, or None before any answer was approved."""
        with self._engine.connect() as connection:
            row = connection.execute(
                select(approved_answer_versions)
                .order_by(approved_answer_versions.c.version.desc())
                .limit(1)
            ).first()
        return self._row(row) if row is not None else None

    def history(self, limit: int = 200) -> tuple[AnswersVersion, ...]:
        """The newest ``limit`` versions, newest first."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(approved_answer_versions)
                .order_by(approved_answer_versions.c.version.desc())
                .limit(limit)
            ).all()
        return tuple(self._row(row) for row in rows)

    def save(
        self,
        answers: Sequence[ApprovedAnswer],
        *,
        base: int,
        next_id: int,
        author: str,
        note: str,
        source: AnswersSource,
    ) -> AnswersVersion:
        """Save ``answers`` as version ``base + 1``.

        Raises :class:`AnswersRejected` for a set that cannot be a version and
        :class:`AnswersConflict` when ``base`` is not the newest version. What the answers say
        must already have passed the checks.
        """
        problems: list[str] = []
        if len(note) > MAX_NOTE:
            problems.append(f"the note is longer than {MAX_NOTE} characters")
        ids = [answer.id for answer in answers]
        if len(set(ids)) != len(ids):
            problems.append("two answers share an id")
        data = [answer.as_json() for answer in answers]
        if len(json.dumps(data, ensure_ascii=False).encode("utf-8")) > MAX_BYTES:
            problems.append(f"the answers are larger than {MAX_BYTES} bytes")
        if problems:
            raise AnswersRejected(problems)
        previous = self.get(base) if base > 0 else None
        if base > 0 and previous is None:
            raise AnswersRejected([f"there is no version {base} to save from"])
        before = {a.id: a for a in previous.answers} if previous else {}
        after = {a.id: a for a in answers}
        changed = tuple(
            sorted(key for key in before.keys() | after.keys() if before.get(key) != after.get(key))
        )
        number = base + 1
        saved_at = self._clock()
        values = {
            "version": number,
            "answers": data,
            "next_id": next_id,
            "author": author[:160],
            "created_at": as_naive_utc(saved_at),
            "note": note.strip(),
            "source": source,
            "changed": list(changed),
        }
        try:
            with self._engine.begin() as connection:
                connection.execute(insert(approved_answer_versions).values(**values))
        except IntegrityError:
            raise AnswersConflict(base, self.latest_number()) from None
        return AnswersVersion(
            number=number,
            answers=tuple(answers),
            next_id=next_id,
            author=str(values["author"]),
            created_at=saved_at.astimezone(UTC),
            note=str(values["note"]),
            source=source,
            changed=changed,
        )

    # ---- uses ------------------------------------------------------------------------

    def record_uses(self, answer_ids: Sequence[str], *, kind: Literal["cited", "kept"]) -> None:
        """One use row per distinct id, now; the rows of one call share a key for their reply."""
        unique = list(dict.fromkeys(answer_ids))
        if not unique:
            return
        stamp = as_naive_utc(self._clock())
        reply = uuid.uuid4().hex
        with self._engine.begin() as connection:
            connection.execute(
                insert(approved_answer_uses),
                [{"answer_id": item, "kind": kind, "at": stamp, "reply": reply} for item in unique],
            )

    def last_uses(self) -> dict[str, datetime]:
        """When each answer was last cited or kept, for the answers that were."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(
                    approved_answer_uses.c.answer_id, func.max(approved_answer_uses.c.at)
                ).group_by(approved_answer_uses.c.answer_id)
            ).all()
        return {answer_id: at.replace(tzinfo=UTC) for answer_id, at in rows}

    def last_citations(self) -> dict[str, datetime]:
        """When each answer was last cited by a reply, for the answers that were."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(approved_answer_uses.c.answer_id, func.max(approved_answer_uses.c.at))
                .where(approved_answer_uses.c.kind == "cited")
                .group_by(approved_answer_uses.c.answer_id)
            ).all()
        return {answer_id: at.replace(tzinfo=UTC) for answer_id, at in rows}

    def citations_since(self, since: datetime) -> int:
        """How many replies cited an approved answer from ``since`` on."""
        with self._engine.connect() as connection:
            found = connection.execute(
                select(func.count(approved_answer_uses.c.reply.distinct())).where(
                    approved_answer_uses.c.kind == "cited",
                    approved_answer_uses.c.at >= as_naive_utc(since),
                )
            ).scalar()
        return int(found or 0)

    def citation_counts(self, since: datetime) -> dict[str, int]:
        """How many replies cited each answer from ``since`` on, for the answers that were."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(approved_answer_uses.c.answer_id, func.count())
                .where(
                    approved_answer_uses.c.kind == "cited",
                    approved_answer_uses.c.at >= as_naive_utc(since),
                )
                .group_by(approved_answer_uses.c.answer_id)
            ).all()
        return {answer_id: int(count) for answer_id, count in rows}

    def forget_uses(self, answer_ids: Sequence[str]) -> None:
        """Drop the use rows of these answers."""
        if answer_ids:
            with self._engine.begin() as connection:
                connection.execute(
                    delete(approved_answer_uses).where(
                        approved_answer_uses.c.answer_id.in_(list(answer_ids))
                    )
                )

    def prune_uses(self, before: datetime) -> int:
        """Delete use rows older than ``before``; returns how many."""
        with self._engine.begin() as connection:
            result = connection.execute(
                delete(approved_answer_uses).where(approved_answer_uses.c.at < as_naive_utc(before))
            )
        return int(result.rowcount or 0)
