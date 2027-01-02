"""The knowledge the assistant answers from, in three layers, with the middle one changing live.

The layers are, in this order:

1. the **hand-written answers** the client's people wrote in the repository;
2. the **approved answers** an administrator approved or wrote in the console
   (:mod:`inbox_core.approved_answers`), kept in the service's database;
3. the **synced entries** a sync built from a website, a Drive folder or Instagram.

The order is the corpus order, which settles a tie in the ranking, and it is why a person's
approved correction of a synced page wins over it. A hand-written answer wins over both, except
one the console took over: an administrator's edit of a hand-written entry is used in that
entry's place, and a removal hides it, until the console's version is dropped. Nothing is
written to the repository; the file's entry is only left out of what the assistant reads.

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
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from inbox_core.approved_answers import SqlAlchemyApprovedAnswers, overrides
from inbox_core.config import KnowledgeSource
from inbox_core.knowledge import (
    DEFAULT_STOPWORDS,
    InMemoryRetriever,
    KnowledgeEntry,
    Passage,
    Retriever,
    WholeKnowledge,
)
from inbox_core.knowledge.hybrid import Embedder, VectorStore
from inbox_core.knowledge.sync import GENERATED_MARK

__all__ = [
    "LiveKnowledge",
    "LiveTitles",
    "layered",
]

logger = logging.getLogger("inbox_core.knowledge")

VECTOR_RETRY_SECONDS = 60.0
"""How often, at most, entries without a vector are embedded again, or every vector after the
embedding model changed: a gateway may still be starting, or an outage may not be over."""


def split_layers(
    entries: Sequence[KnowledgeEntry],
    *,
    knowledge_file: Path | None,
    sources: Sequence[KnowledgeSource],
) -> tuple[tuple[KnowledgeEntry, ...], tuple[KnowledgeEntry, ...]]:
    """The loaded entries as ``(hand-written, synced)``, each in file order.

    A knowledge file a person wrote (it lacks the header a sync writes) is hand-written whole.
    A synced file does not say where its hand-written answers end, but every entry a sync
    builds has an id of its source's id, a hyphen and a digest (:mod:`inbox_core.knowledge.sync`,
    :mod:`inbox_core.knowledge.instagram`). So an entry is synced when its id starts that way
    for a configured source that is not ``markdown``, and hand-written otherwise. This reads
    nothing but the configuration, because a host mounts only that file and the knowledge file.
    """
    if knowledge_file is None:
        return tuple(entries), ()
    try:
        generated = GENERATED_MARK in knowledge_file.read_text(encoding="utf-8")
    except OSError:
        generated = False
    if not generated:
        return tuple(entries), ()
    prefixes = tuple(f"{source.id}-" for source in sources if source.type != "markdown")
    hand = tuple(entry for entry in entries if not entry.id.startswith(prefixes))
    synced = tuple(entry for entry in entries if entry.id.startswith(prefixes))
    return hand, synced


def layered(
    hand_written: Sequence[KnowledgeEntry],
    approved: Sequence[KnowledgeEntry],
    synced: Sequence[KnowledgeEntry],
    replaced: Mapping[str, str] | None = None,
) -> tuple[KnowledgeEntry, ...]:
    """The three layers in order, leaving out an approved entry whose id another layer uses.

    A hand-written or synced entry always wins: a duplicate id would stop the retriever being
    built, and an approved answer is saved only under an id the file does not use. The one
    exception is ``replaced``, which maps a hand-written entry's id to the approved entry used
    in its place (at its position, so a tie in the ranking breaks as before) or to ``""`` for
    an entry left out. The console's version keeps the file entry's id and URL, so whatever names
    that entry (a quick reply, a cited source) still finds it.
    """
    replaced = replaced or {}
    by_id = {entry.id: entry for entry in approved}
    used: set[str] = set()
    hand: list[KnowledgeEntry] = []
    for entry in hand_written:
        if entry.id not in replaced:
            hand.append(entry)
            continue
        wanted = by_id.get(replaced[entry.id])
        if wanted is not None:
            hand.append(replace(wanted, id=entry.id, url=entry.url))
            used.add(wanted.id)
    taken = {entry.id for entry in (*hand_written, *synced)}
    kept = [entry for entry in approved if entry.id not in taken and entry.id not in used]
    return (*hand, *kept, *synced)


@dataclass(frozen=True)
class KnowledgeView:
    """One fixed set of entries, with both ways to search it."""

    entries: tuple[KnowledgeEntry, ...]
    approved: tuple[KnowledgeEntry, ...]
    number: int
    replaced: Mapping[str, str]
    ranked: InMemoryRetriever
    whole: WholeKnowledge
    vectors: VectorStore | None = None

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
        embedder: Embedder | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clock = clock
        self._stopwords = stopwords
        self._vectors = VectorStore(embedder) if embedder is not None else None
        self._hand = tuple(hand_written)
        self._synced = tuple(synced)
        self._answers = answers
        self._lock = threading.Lock()
        self._failed = 0
        self._view = self._build((), 0, {})
        self._next_refresh = self._clock() + VECTOR_RETRY_SECONDS
        self.catch_up()

    def _build(
        self,
        approved: Sequence[KnowledgeEntry],
        number: int,
        replaced: Mapping[str, str],
        *,
        live: bool = True,
    ) -> KnowledgeView:
        entries = layered(self._hand, approved, self._synced, replaced)
        if self._vectors is not None:
            # Only entries without a vector are embedded: at start, all; at an approved-answer
            # save, the new one. Never raises, so a gateway outage cannot fail a save.
            self._vectors.sync(entries, retain=live)
        shadowed = {entry.id for entry in (*self._hand, *self._synced)}
        kept = tuple(entry for entry in approved if entry.id not in shadowed)
        return KnowledgeView(
            entries,
            kept,
            number,
            dict(replaced),
            InMemoryRetriever(entries, stopwords=self._stopwords),
            WholeKnowledge(entries),
            self._vectors,
        )

    @property
    def vectors(self) -> VectorStore | None:
        """The entries' vectors, or None when no embedding model is set."""
        return self._vectors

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

    def source_counts(self, sources: Sequence[KnowledgeSource]) -> dict[str, int]:
        """The loaded entries of each configured source, by source id.

        A synced entry belongs to the source whose id, then a hyphen, begins its id; the longest
        such id wins, so ``site`` does not take ``site-2``'s entries. The hand-written answers
        belong to the one ``markdown`` source, and are left out when there are several, since
        the entries do not say which wrote them. Approved answers belong to no source.
        """
        counts = {source.id: 0 for source in sources}
        by_length = sorted((s.id for s in sources if s.type != "markdown"), key=len, reverse=True)
        for entry in self._synced:
            owner = next((sid for sid in by_length if entry.id.startswith(f"{sid}-")), None)
            if owner is not None:
                counts[owner] += 1
        markdown = [s.id for s in sources if s.type == "markdown"]
        if len(markdown) == 1:
            counts[markdown[0]] = len(self._hand)
        elif markdown:
            for sid in markdown:
                del counts[sid]
        return counts

    def view(self) -> KnowledgeView:
        """The knowledge as it is now, fixed: later versions never change it."""
        return self._view

    def pinned(self) -> KnowledgeView:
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

    def _refresh_vectors(self) -> None:
        """Make the vectors up again when entries lack one or the model changed. Never raises."""
        vectors = self._vectors
        now = self._clock()
        if vectors is None or now < self._next_refresh:
            return
        self._next_refresh = now + VECTOR_RETRY_SECONDS
        with self._lock:
            view = self._view
            if vectors.stale or vectors.missing(view.entries):
                vectors.refresh(view.entries)

    def catch_up(self) -> None:
        """Run the newest approved answers, if this process is behind. Never raises."""
        self._refresh_vectors()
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
                entries, replaced = overrides(version.answers)
                self._view = self._build(entries, newest, replaced)
            except Exception as exc:
                self._failed = newest
                logger.warning(
                    "approved answers version %d could not be built (%s); still running %d",
                    newest,
                    type(exc).__name__,
                    self._view.number,
                )

    def preview(
        self, approved: Sequence[KnowledgeEntry], replaced: Mapping[str, str] | None = None
    ) -> KnowledgeView:
        """The knowledge as it would be with ``approved`` as the middle layer. Changes nothing.

        ``replaced`` is the console's takeovers of hand-written entries that go with ``approved``;
        it is the running ones when not given.
        """
        return self._build(
            approved,
            self._view.number,
            self._view.replaced if replaced is None else replaced,
            live=False,
        )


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
