"""Hybrid search: keyword and embedding lists fused by reciprocal rank.

:class:`HybridRetriever` answers ``knowledge.answering = "retrieval"`` when an
embedding model is set. For each question it takes two lists and fuses them:

- the keyword list: the BM25 top :data:`KEYWORD_DEPTH` (:class:`InMemoryRetriever`), limited to
  passages at or over the answer's ``min_score`` or a phrase match, so a
  weak keyword hit never votes;
- the embedding list: the :data:`EMBEDDING_DEPTH` entries whose vectors are most similar to the
  question's (cosine), with no cut-off, because on every model measured the
  similarity of right matches and of unanswerable questions overlap. The model's refusal and
  the code checks that follow keep doing that work.

Each list adds ``1 / (RRF_K + place)`` to an entry, places counted from 1, and the best
answer's limit (3) fused entries go on. Embeddings come from an :class:`Embedder`, in
practice one call to a LiteLLM gateway route; vectors live in memory in a :class:`VectorStore`.

When the question cannot be embedded (the call fails or times out, no entry has a vector, or
the embedding model now serving is not the one that made the vectors) the retriever answers
from the keyword passages alone, as it did before, and logs it; the log line names the
exception's type, never a word of the question. :attr:`VectorStore.stale` then says the vectors
must be made again, which :meth:`VectorStore.refresh` does.
"""

from __future__ import annotations

import hashlib
import logging
import math
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol

from inbox_core.knowledge import InMemoryRetriever, KnowledgeEntry, Passage

__all__ = [
    "EMBEDDING_DEPTH",
    "KEYWORD_DEPTH",
    "RRF_K",
    "Embedder",
    "HybridRetriever",
    "HybridView",
    "VectorStore",
    "embedding_text",
]

logger = logging.getLogger(__name__)

RRF_K = 60
"""Reciprocal rank fusion's constant: a list adds ``1 / (RRF_K + place)``."""

KEYWORD_DEPTH = 10
"""How many floored keyword passages vote."""

EMBEDDING_DEPTH = 10
"""How many nearest entries vote."""

_BATCH = 100
"""Entries embedded per call, so one call stays small whatever the knowledge's size."""


class Embedder(Protocol):
    """Turns texts into vectors, one per text, in order. Raises when the call fails."""

    @property
    def model(self) -> str:
        """The embedding model's name; vectors of two models are never compared."""
        ...

    @property
    def served(self) -> str:
        """The model that made the latest vectors, as the provider reported it; empty if unknown.

        A gateway route keeps its name when the model behind it changes, so this is what shows
        that vectors made earlier can no longer be compared with a question embedded now.
        """
        ...

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One vector for each of ``texts``."""
        ...


def embedding_text(entry: KnowledgeEntry) -> str:
    """What an entry is embedded as: its title, its keywords and its text."""
    return "\n".join((entry.title, ", ".join(entry.keywords), entry.text))


def _unit(vector: Sequence[float]) -> tuple[float, ...]:
    norm = math.sqrt(sum(x * x for x in vector))
    if not norm or not math.isfinite(norm):
        raise ValueError("an embedding has no length")
    return tuple(x / norm for x in vector)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class VectorStore:
    """The entries' vectors for one embedding model, in memory.

    A vector is kept by entry id and the digest of the text it was made from, so an entry
    changed since is embedded again and an entry saved (an approved answer) is the only one
    embedded when knowledge grows. When the model serving the embedding route changes, a
    question no longer matches the vectors: :attr:`stale` is set and :meth:`refresh` makes them
    all again.
    """

    def __init__(self, embedder: Embedder) -> None:
        self._lock = threading.Lock()
        self._embedder = embedder
        self._vectors: dict[tuple[str, str], tuple[float, ...]] = {}
        self._served = ""
        self._stale = False
        self.fallbacks = 0
        """How many questions were answered from keyword passages because they were not embedded."""

    def __len__(self) -> int:
        return len(self._vectors)

    @property
    def stale(self) -> bool:
        """True when the vectors were made by a model other than the one embedding questions."""
        return self._stale

    def note_fallback(self) -> None:
        """Count one question answered from keyword passages."""
        with self._lock:
            self.fallbacks += 1

    def missing(self, entries: Iterable[KnowledgeEntry]) -> bool:
        """Whether some entry has no vector (or a vector of its older text)."""
        with self._lock:
            have = self._vectors
            return any((e.id, _digest(embedding_text(e))) not in have for e in entries)

    def refresh(self, entries: Iterable[KnowledgeEntry]) -> int:
        """Embed what is missing, all of it again when :attr:`stale`; how many are missing after."""
        with self._lock:
            if self._stale:
                self._vectors = {}
                self._served = ""
                self._stale = False
        return self.sync(entries, retain=True)

    def sync(self, entries: Iterable[KnowledgeEntry], *, retain: bool = False) -> int:
        """Embed each entry that has no vector yet; how many are missing afterwards.

        Never raises: an entry that could not be embedded has no vector and leaves the
        embedding list, and a later sync tries it again. ``retain`` also forgets the
        vectors of entries not in ``entries``.
        """
        entries = tuple(entries)
        embedder = self._embedder
        with self._lock:
            have = dict(self._vectors)
        keys = {(e.id, _digest(embedding_text(e))): e for e in entries}
        missing = [key for key in keys if key not in have]
        made: dict[tuple[str, str], tuple[float, ...]] = {}
        served = ""
        failed = 0
        for start in range(0, len(missing), _BATCH):
            chunk = missing[start : start + _BATCH]
            try:
                vectors = embedder.embed([embedding_text(keys[key]) for key in chunk])
                if len(vectors) != len(chunk):
                    raise ValueError("wrong number of embeddings")
                made.update(zip(chunk, (_unit(v) for v in vectors), strict=True))
                served = embedder.served or served
            except Exception as exc:
                failed += len(chunk)
                logger.warning(
                    "embedding %d knowledge entries failed (%s)", len(chunk), type(exc).__name__
                )
        with self._lock:
            self._vectors.update(made)
            self._served = self._served or served
            if retain:
                self._vectors = {k: v for k, v in self._vectors.items() if k in keys}
        return failed

    def nearest(self, entries: Sequence[KnowledgeEntry], query: str, depth: int) -> list[str]:
        """Ids of the ``depth`` entries most similar to ``query``, best first.

        Raises when nothing can be compared: no entry has a vector (no call is made), the
        question cannot be embedded, or the model now embedding is not the one that made the
        vectors, which sets :attr:`stale`. Entries without a vector are left out.
        """
        with self._lock:
            vectors = self._vectors
            served = self._served
        if not vectors:
            raise LookupError("no entry has a vector")
        (raw,) = self._embedder.embed([query])
        question = _unit(raw)
        now = self._embedder.served
        if len(next(iter(vectors.values()))) != len(question) or (served and now and now != served):
            self._stale = True
            raise LookupError("the embedding model changed")
        scored: list[tuple[float, int, str]] = []
        for place, entry in enumerate(entries):
            vector = vectors.get((entry.id, _digest(embedding_text(entry))))
            if vector is not None:
                score = sum(a * b for a, b in zip(vector, question, strict=True))
                scored.append((score, place, entry.id))
        scored.sort(key=lambda row: (-row[0], row[1]))
        return [entry_id for _, _, entry_id in scored[:depth]]


@dataclass(frozen=True)
class HybridView:
    """One fixed set of entries searched by keyword and by embedding.

    ``floor`` is the answer's ``min_score``: a keyword passage under it, and not a phrase
    match, does not vote.
    """

    ranked: InMemoryRetriever
    vectors: VectorStore
    floor: float

    @property
    def entries(self) -> tuple[KnowledgeEntry, ...]:
        """Every entry searched."""
        return self.ranked.entries

    def pinned(self) -> HybridView:
        """The view itself: it never changes."""
        return self

    def search(self, query: str, *, limit: int) -> list[Passage]:
        """Up to ``limit`` fused passages, best first, or the keyword passages alone.

        A fused passage's score is its reciprocal rank sum, not BM25 units, and it is marked
        :attr:`Passage.floored`: its keyword vote was floored already, and an entry only the
        embedding list found has no BM25 score to compare. :attr:`Passage.keyword` says the
        keyword list voted for it, so a message no keyword cleared can be searched again with
        the question it follows.
        """
        found = self.ranked.search(query, limit=len(self.ranked.entries))
        try:
            nearest = self.vectors.nearest(self.ranked.entries, query, EMBEDDING_DEPTH)
            if not nearest:
                raise LookupError("no entry has a vector")
        except Exception as exc:
            self.vectors.note_fallback()
            logger.warning(
                "embedding the question failed (%s); answering from keyword passages",
                type(exc).__name__,
            )
            return found[:limit]
        keyword = [p for p in found if p.score >= self.floor or p.phrase_match][:KEYWORD_DEPTH]
        by_id = {p.entry.id: p for p in found}
        entries = {e.id: e for e in self.ranked.entries}
        voted = {p.entry.id for p in keyword}
        fused: dict[str, float] = {}
        for lst in ([p.entry.id for p in keyword], nearest):
            for place, entry_id in enumerate(lst, start=1):
                fused[entry_id] = fused.get(entry_id, 0.0) + 1 / (RRF_K + place)
        order = {e.id: i for i, e in enumerate(self.ranked.entries)}
        best = sorted(fused, key=lambda i: (-fused[i], order[i]))[:limit]
        return [
            Passage(
                entries[i],
                round(fused[i], 6),
                by_id[i].phrase_match if i in by_id else False,
                floored=True,
                keyword=i in voted,
            )
            for i in best
        ]


class _Source(Protocol):
    def pinned(self) -> HybridViewSource: ...


class HybridViewSource(Protocol):
    """A fixed set of entries with its keyword search and vectors."""

    @property
    def ranked(self) -> InMemoryRetriever:
        """The keyword search."""
        ...

    @property
    def vectors(self) -> VectorStore | None:
        """The vectors, or None when no embedding model is set."""
        ...


class HybridRetriever:
    """A :class:`Retriever` that searches ``source``'s knowledge as it is when a message begins."""

    def __init__(self, source: _Source, *, floor: float) -> None:
        if floor < 0:
            raise ValueError("floor must not be negative")
        self._source = source
        self._floor = floor

    def pinned(self) -> HybridView:
        """A fixed view for one message."""
        view = self._source.pinned()
        vectors = view.vectors
        if vectors is None:
            raise LookupError("hybrid search needs an embedding model")
        return HybridView(view.ranked, vectors, self._floor)

    def search(self, query: str, *, limit: int) -> list[Passage]:
        """Fused passages now."""
        return self.pinned().search(query, limit=limit)
