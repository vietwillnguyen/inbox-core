"""The BM25 retriever matches words typed with or without their accents."""

from __future__ import annotations

import pytest

from inbox_core.knowledge import InMemoryRetriever, KnowledgeEntry

ENTRIES = (
    KnowledgeEntry("vn-1", "Lớp học tiếng Anh", "Lớp học miễn phí vào thứ Bảy cho trẻ em."),
    KnowledgeEntry("vn-2", "Địa điểm", "Chúng tôi ở Đà Nẵng, gần chợ."),
    KnowledgeEntry("es-1", "Horario", "Abrimos el sábado por la mañana."),
    KnowledgeEntry("en-1", "Cafe menu", "Our cafe serves tea and cake."),
)


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("lop hoc tieng anh mien phi", "vn-1"),
        ("Lớp học tiếng Anh", "vn-1"),
        ("LOP HOC", "vn-1"),
        ("da nang", "vn-2"),
        ("Đà Nẵng", "vn-2"),
        ("dia diem", "vn-2"),
        ("sabado manana", "es-1"),
        ("café", "en-1"),
    ],
)
def test_a_query_finds_its_entry_with_or_without_accents(query: str, expected: str) -> None:
    found = InMemoryRetriever(ENTRIES).search(query, limit=1)
    assert [passage.entry.id for passage in found] == [expected]


def test_accented_and_plain_queries_score_the_same() -> None:
    retriever = InMemoryRetriever(ENTRIES)
    accented = retriever.search("Lớp học miễn phí", limit=4)
    plain = retriever.search("lop hoc mien phi", limit=4)
    assert [(p.entry.id, p.score) for p in accented] == [(p.entry.id, p.score) for p in plain]


def test_stopwords_with_accents_are_folded_too() -> None:
    retriever = InMemoryRetriever(ENTRIES, stopwords=frozenset({"vào", "cho"}))
    # Only stopwords: nothing to search for, whichever way they are typed.
    assert retriever.search("vao cho", limit=4) == []
    assert retriever.search("vào cho", limit=4) == []
