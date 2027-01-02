"""Hybrid search: reciprocal rank fusion of a floored keyword list and an embedding list.

Intent: INC-277's approved plan, part build-hybrid-search. Keyword (BM25) top 10 limited to
passages over min_score or a phrase match, embedding top 10 by cosine, each list adding
1 / (60 + place), top 3 kept; an embedding failure or timeout answers from keyword passages
alone and is recorded; no cosine cut-off.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

import pytest

from inbox_core.knowledge import InMemoryRetriever, KnowledgeEntry
from inbox_core.knowledge.hybrid import HybridRetriever, HybridView, VectorStore

# Made-up demo shop entries. Axis 0 is hours, 1 is storage, 2 is repairs.
HOURS = KnowledgeEntry(
    "QCW-01",
    "Opening hours",
    "The shop opens at 8am Tuesday to Friday and closes at 4pm on Saturdays.",
    keywords=("what time do you open",),
)
STORAGE = KnowledgeEntry(
    "QCW-02", "Secure bike parking", "Customers may lock a bike in the courtyard cage overnight."
)
REPAIRS = KnowledgeEntry(
    "QCW-03", "Puncture repair", "A puncture repair takes one hour and costs 15 pounds."
)
ENTRIES = (HOURS, STORAGE, REPAIRS)

VECTORS = {
    HOURS.title: [1.0, 0.0, 0.0],
    STORAGE.title: [0.0, 1.0, 0.0],
    REPAIRS.title: [0.0, 0.0, 1.0],
    # Questions: the second number is near storage and a little near hours.
    "can i leave my bike overnight": [0.3, 1.0, 0.0],
    "when are you open": [1.0, 0.0, 0.1],
    "my tyre keeps going flat": [0.0, 0.0, 1.0],
    # Its words are a keyword of the hours entry, but the embedding sits on repairs.
    "what time do you open": [0.0, 0.0, 1.0],
    "is the moon cheese": [0.0, 0.0, -1.0],
    "and on sunday?": [0.0, 1.0, 0.0],
}


class FakeEmbedder:
    """Typed vectors by the first line of a text, and a count of calls."""

    model = "fake-embedding-1"
    served = "fake-embedding-1"

    def __init__(self, fail: Exception | None = None) -> None:
        self.fail = fail
        self.calls: list[int] = []

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(len(texts))
        if self.fail is not None:
            raise self.fail
        return [VECTORS[text.split("\n")[0]] for text in texts]


def is_stale(store: VectorStore) -> bool:
    return store.stale


def view(embedder: FakeEmbedder, floor: float = 0.5) -> tuple[HybridView, VectorStore]:
    store = VectorStore(embedder)
    assert store.sync(ENTRIES) == 0
    return HybridView(InMemoryRetriever(ENTRIES), store, floor), store


def test_an_entry_only_the_embedding_list_finds_is_given_to_the_model() -> None:
    hybrid, _ = view(FakeEmbedder())

    found = hybrid.search("my tyre keeps going flat", limit=3)

    # No word of the question is in any entry, so BM25 finds nothing: repairs is embedding place 1.
    assert found[0].entry.id == "QCW-03"
    assert found[0].score == round(1 / 61, 6)
    assert found[0].floored


def test_an_entry_in_both_lists_adds_both_reciprocal_ranks() -> None:
    hybrid, _ = view(FakeEmbedder(), floor=0.5)

    found = hybrid.search("when are you open", limit=3)

    # Hours is keyword place 1 ("open" is in its text) and embedding place 1; the cosines to
    # the question put repairs (0.1) before storage (0), each on the embedding list alone.
    assert [p.entry.id for p in found] == ["QCW-01", "QCW-03", "QCW-02"]
    assert [p.score for p in found] == [
        round(1 / 61 + 1 / 61, 6),
        round(1 / 62, 6),
        round(1 / 63, 6),
    ]


def test_a_keyword_passage_under_the_floor_does_not_vote() -> None:
    hybrid, _ = view(FakeEmbedder(), floor=1000.0)

    found = hybrid.search("when are you open", limit=3)

    assert found[0].score == round(1 / 61, 6)


def test_a_phrase_match_votes_whatever_the_floor() -> None:
    hybrid, _ = view(FakeEmbedder(), floor=1000.0)

    found = hybrid.search("what time do you open", limit=3)

    # Repairs is embedding place 1; hours is a phrase match (keyword place 1) and embedding place 2.
    assert [p.entry.id for p in found] == ["QCW-01", "QCW-03", "QCW-02"]
    assert found[0].phrase_match
    assert found[0].score == round(1 / 61 + 1 / 62, 6)


def test_no_cosine_cut_off_an_unrelated_question_still_gets_three_passages() -> None:
    hybrid, _ = view(FakeEmbedder())

    assert len(hybrid.search("is the moon cheese", limit=3)) == 3


@pytest.mark.parametrize("failure", [RuntimeError("gateway down"), TimeoutError("too slow")])
def test_a_failed_or_slow_embedding_answers_from_keyword_passages_and_is_recorded(
    failure: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    embedder = FakeEmbedder()
    hybrid, store = view(embedder)
    embedder.fail = failure  # the entries were embedded; now the question's call fails
    question = "when are you open"

    with caplog.at_level(logging.WARNING):
        found = hybrid.search(question, limit=3)

    keyword = InMemoryRetriever(ENTRIES).search(question, limit=3)
    assert found == keyword
    assert not any(p.floored for p in found)
    assert store.fallbacks == 1
    assert type(failure).__name__ in caplog.text
    assert question not in caplog.text
    assert str(failure) not in caplog.text


def test_entries_nobody_could_embed_fall_back_to_keyword() -> None:
    store = VectorStore(FakeEmbedder(fail=RuntimeError("down")))
    assert store.sync(ENTRIES) == 3

    found = HybridView(InMemoryRetriever(ENTRIES), store, 0.5).search("when are you open", limit=3)

    assert found == InMemoryRetriever(ENTRIES).search("when are you open", limit=3)
    assert store.fallbacks == 1


def test_only_entries_without_a_vector_are_embedded_again() -> None:
    embedder = FakeEmbedder()
    store = VectorStore(embedder)
    store.sync(ENTRIES)
    extra = KnowledgeEntry("QCW-04", "Opening hours", "Closed on bank holidays.")

    store.sync((*ENTRIES, extra))

    assert embedder.calls == [3, 1]


def test_a_model_change_behind_the_route_is_answered_by_keyword_then_every_vector_is_remade() -> (
    None
):
    embedder = FakeEmbedder()
    hybrid, store = view(embedder)
    embedder.served = "fake-embedding-2"  # the gateway now serves another model on the same route
    question = "when are you open"

    found = hybrid.search(question, limit=3)

    assert found == InMemoryRetriever(ENTRIES).search(question, limit=3)
    assert is_stale(store)
    assert store.fallbacks == 1

    assert store.refresh(ENTRIES) == 0
    assert not is_stale(store)
    assert embedder.calls == [3, 1, 3]
    assert hybrid.search(question, limit=3)[0].floored


def test_vectors_of_another_size_are_never_compared() -> None:
    embedder = FakeEmbedder()
    hybrid, store = view(embedder)
    VECTORS["opening hours"] = [1.0, 0.0, 0.0, 0.0]

    found = hybrid.search("opening hours", limit=3)

    assert found == InMemoryRetriever(ENTRIES).search("opening hours", limit=3)
    assert is_stale(store)


def test_with_no_vector_at_all_the_question_is_not_sent_to_the_gateway() -> None:
    embedder = FakeEmbedder(fail=RuntimeError("down"))
    store = VectorStore(embedder)
    store.sync(ENTRIES)
    embedder.calls.clear()

    found = HybridView(InMemoryRetriever(ENTRIES), store, 0.5).search("when are you open", limit=3)

    assert found == InMemoryRetriever(ENTRIES).search("when are you open", limit=3)
    assert embedder.calls == []


def test_the_retriever_pins_a_view_of_the_source_and_needs_vectors() -> None:
    class Source:
        def __init__(self, vectors: VectorStore | None) -> None:
            self.ranked = InMemoryRetriever(ENTRIES)
            self.vectors = vectors

        def pinned(self) -> Source:
            return self

    store = VectorStore(FakeEmbedder())
    store.sync(ENTRIES)

    assert (
        HybridRetriever(Source(store), floor=0.5)
        .search("my tyre keeps going flat", limit=1)[0]
        .entry.id
        == "QCW-03"
    )
    with pytest.raises(LookupError, match="embedding model"):
        HybridRetriever(Source(None), floor=0.5).pinned()
    with pytest.raises(ValueError, match="floor"):
        HybridRetriever(Source(store), floor=-1)
