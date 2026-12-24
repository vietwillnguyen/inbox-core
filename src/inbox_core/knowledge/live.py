"""The knowledge the assistant answers from, in three layers, with the middle one changing live.

The layers are, in this order:

1. the **hand-written answers** the client's people wrote in the repository;
2. the **approved answers** an administrator approved or wrote in the console
   (:mod:`inbox_core.approved_answers`), kept in the service's database;
3. the **synced entries** a sync built from a website, a Drive folder or Instagram.

The order is the corpus order, which settles a tie in the ranking, and it is why a person's
approved correction of a synced page wins over it. A hand-written answer wins over both.

:class:`LiveKnowledge` catches up to the newest version of the approved answers the way
:class:`inbox_core.chatwoot.live.LiveSettings` catches up to the newest settings: one cheap read
of the newest version number per message, and a rebuild only when it moved, so an approval made
through one worker reaches every worker with its next message. It never raises: a version that
cannot be read or built changes nothing.

**A message in flight keeps its knowledge.** A handler asks for :meth:`LiveKnowledge.pinned`
once per message and searches that fixed view, so an approval that lands while a message is
being answered changes the next message and not this one.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from inbox_core.approved_answers import SqlAlchemyApprovedAnswers
from inbox_core.config import KnowledgeSource
from inbox_core.knowledge import (
    DEFAULT_STOPWORDS,
    WHOLE_LIMIT,
    InMemoryRetriever,
    KnowledgeEntry,
    Passage,
    Retriever,
    WholeKnowledge,
    load_markdown_knowledge,
)
from inbox_core.knowledge.sync import GENERATED_MARK

__all__ = [
    "WHOLE_LIMIT",
    "LiveKnowledge",
    "LiveTitles",
    "layered",
]

logger = logging.getLogger("inbox_core.knowledge")


def split_layers(
    entries: Sequence[KnowledgeEntry],
    *,
    knowledge_file: Path | None,
    sources: Sequence[KnowledgeSource],
    config_dir: Path | None,
) -> tuple[tuple[KnowledgeEntry, ...], tuple[KnowledgeEntry, ...]]:
    """The loaded entries as ``(hand-written, synced)``, each in file order.

    A knowledge file a person wrote (it lacks the header a sync writes) is hand-written whole.
    A synced file puts the hand-written answers first, but does not say where they end, so they
    are the entries whose ids are in the client's ``markdown`` sources, found relative to the
    configuration file; one that cannot be read leaves its entries counted as synced, which only
    means the title check for approved answers does not see them.
    """
    if knowledge_file is None:
        return tuple(entries), ()
    try:
        generated = GENERATED_MARK in knowledge_file.read_text(encoding="utf-8")
    except OSError:
        generated = False
    if not generated:
        return tuple(entries), ()
    written: set[str] = set()
    for source in sources:
        if source.type != "markdown" or config_dir is None or not source.path:
            continue
        try:
            written |= {e.id for e in load_markdown_knowledge(config_dir / source.path)}
        except (OSError, ValueError):
            logger.warning("a hand-written answers file could not be read for its entry ids")
    hand = tuple(entry for entry in entries if entry.id in written)
    synced = tuple(entry for entry in entries if entry.id not in written)
    return hand, synced


def layered(
    hand_written: Sequence[KnowledgeEntry],
    approved: Sequence[KnowledgeEntry],
    synced: Sequence[KnowledgeEntry],
) -> tuple[KnowledgeEntry, ...]:
    """The three layers in order, leaving out an approved entry whose id another layer uses.

    A hand-written or synced entry always wins: a duplicate id would stop the retriever being
    built, and an approved answer is saved only under an id the file does not use.
    """
    taken = {entry.id for entry in (*hand_written, *synced)}
    kept = [entry for entry in approved if entry.id not in taken]
    return (*hand_written, *kept, *synced)


@dataclass(frozen=True)
class KnowledgeView:
    """One fixed set of entries, with both ways to search it."""

    entries: tuple[KnowledgeEntry, ...]
    approved: tuple[KnowledgeEntry, ...]
    number: int
    ranked: InMemoryRetriever
    whole: WholeKnowledge

    def search(self, query: str, *, limit: int) -> list[Passage]:
        return self.ranked.search(query, limit=limit)

    def pinned(self) -> KnowledgeView:
        return self


class _LiveWhole:
    """Every entry whatever the question, of the knowledge as it is when asked."""

    def __init__(self, knowledge: LiveKnowledge) -> None:
        self._knowledge = knowledge

    @property
    def entries(self) -> tuple[KnowledgeEntry, ...]:
        return self._knowledge.entries

    def search(self, query: str, *, limit: int) -> list[Passage]:
        return self._knowledge.view().whole.search(query, limit=limit)

    def pinned(self) -> Retriever:
        return self._knowledge.view().whole


class LiveKnowledge:
    """Hand-written, approved and synced entries as one retriever whose approved layer is live."""

    def __init__(
        self,
        hand_written: Sequence[KnowledgeEntry],
        synced: Sequence[KnowledgeEntry],
        *,
        answers: SqlAlchemyApprovedAnswers | None = None,
        stopwords: frozenset[str] = DEFAULT_STOPWORDS,
    ) -> None:
        self._stopwords = stopwords
        self._hand = tuple(hand_written)
        self._synced = tuple(synced)
        self._answers = answers
        self._lock = threading.Lock()
        self._failed = 0
        self._view = self._build((), 0)
        self.catch_up()

    def _build(self, approved: Sequence[KnowledgeEntry], number: int) -> KnowledgeView:
        entries = layered(self._hand, approved, self._synced)
        taken = {entry.id for entry in (*self._hand, *self._synced)}
        kept = tuple(entry for entry in approved if entry.id not in taken)
        return KnowledgeView(
            entries,
            kept,
            number,
            InMemoryRetriever(entries, stopwords=self._stopwords),
            WholeKnowledge(entries),
        )

    @property
    def hand_written(self) -> tuple[KnowledgeEntry, ...]:
        """The first layer."""
        return self._hand

    @property
    def synced(self) -> tuple[KnowledgeEntry, ...]:
        """The third layer."""
        return self._synced

    @property
    def approved(self) -> tuple[KnowledgeEntry, ...]:
        """The approved answers now, the second layer."""
        return self._view.approved

    @property
    def number(self) -> int:
        """The version of the approved answers this process runs; 0 before any."""
        return self._view.number

    @property
    def entries(self) -> tuple[KnowledgeEntry, ...]:
        """Every entry now, in order."""
        return self._view.entries

    @property
    def tokens(self) -> int:
        """The estimated size of the knowledge now, as a whole-knowledge generator is given it."""
        return self._view.whole.tokens

    def view(self) -> KnowledgeView:
        """The knowledge as it is now, fixed: later versions never change it."""
        return self._view

    def pinned(self) -> Retriever:
        """A fixed view to search for one message."""
        return self._view

    def whole(self) -> Retriever:
        """A retriever of every entry, whatever the question, that follows the live knowledge."""
        return _LiveWhole(self)

    def search(self, query: str, *, limit: int) -> list[Passage]:
        """The best entries now."""
        return self._view.search(query, limit=limit)

    def by_id(self) -> dict[str, KnowledgeEntry]:
        """Every entry now by id."""
        return {entry.id: entry for entry in self._view.entries}

    def catch_up(self) -> None:
        """Run the newest approved answers, if this process is behind. Never raises."""
        if self._answers is None:
            return
        try:
            newest = self._answers.latest_number()
        except Exception as exc:
            logger.warning("approved answers could not be read (%s)", type(exc).__name__)
            return
        if newest in (self._view.number, self._failed, 0):
            return
        with self._lock:
            if newest in (self._view.number, self._failed):
                return
            try:
                version = self._answers.get(newest)
                if version is None:
                    return
                self._view = self._build([a.entry() for a in version.answers], newest)
            except Exception as exc:
                self._failed = newest
                logger.warning(
                    "approved answers version %d could not be built (%s); still running %d",
                    newest,
                    type(exc).__name__,
                    self._view.number,
                )

    def preview(self, approved: Sequence[KnowledgeEntry]) -> KnowledgeView:
        """The knowledge as it would be with ``approved`` as the middle layer. Changes nothing."""
        return self._build(approved, self._view.number)


class LiveEntries(Mapping[str, KnowledgeEntry]):
    """Every entry by id, of the knowledge as it is when read."""

    def __init__(self, knowledge: LiveKnowledge) -> None:
        self._knowledge = knowledge

    def __getitem__(self, key: str) -> KnowledgeEntry:
        return self._knowledge.by_id()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._knowledge.by_id())

    def __len__(self) -> int:
        return len(self._knowledge.entries)


class LiveTitles(Mapping[str, str]):
    """Each entry's title by id, of the knowledge as it is when read."""

    def __init__(self, knowledge: LiveKnowledge) -> None:
        self._knowledge = knowledge

    def __getitem__(self, key: str) -> str:
        for entry in self._knowledge.entries:
            if entry.id == key:
                return entry.title
        raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        return iter(entry.id for entry in self._knowledge.entries)

    def __len__(self) -> int:
        return len(self._knowledge.entries)
