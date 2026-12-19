"""Vietnamese function words do not decide which entry answers (inbox EVAL_RESULTS follow-up 4)."""

from __future__ import annotations

import pytest

from inbox_core.knowledge import DEFAULT_STOPWORDS, InMemoryRetriever, KnowledgeEntry, fold

ENTRIES = (
    KnowledgeEntry("hours", "Giờ học", "Lớp học của các bạn nhỏ diễn ra vào chiều thứ Năm."),
    KnowledgeEntry(
        "where", "Địa điểm", "Các lớp của chúng tôi ở một trường học tại quận Bình Thạnh."
    ),
    KnowledgeEntry(
        "donate", "Quyên góp", "Bạn có thể quyên góp sách cho các em nhỏ của chúng tôi."
    ),
)


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Các bạn cho mình hỏi lớp học diễn ra khi nào", "hours"),
        ("cac ban cho minh hoi lop hoc dien ra khi nao", "hours"),
        ("Mình muốn quyên góp sách của các bạn", "donate"),
    ],
)
def test_function_words_do_not_decide_the_ranking(query: str, expected: str) -> None:
    found = InMemoryRetriever(ENTRIES).search(query, limit=1)
    assert [passage.entry.id for passage in found] == [expected]


def test_a_question_of_function_words_alone_finds_nothing() -> None:
    assert InMemoryRetriever(ENTRIES).search("Các bạn có không ạ", limit=3) == []


def test_function_words_add_no_score() -> None:
    retriever = InMemoryRetriever(ENTRIES)
    plain = retriever.search("quyên góp sách", limit=3)
    padded = retriever.search("các bạn của mình cho quyên góp sách", limit=3)
    assert [(p.entry.id, p.score) for p in padded] == [(p.entry.id, p.score) for p in plain]


@pytest.mark.parametrize("word", ["đâu", "khi", "nào", "đã", "nhà", "gì"])
def test_question_words_and_names_are_kept_as_search_terms(word: str) -> None:
    assert fold(word) not in {fold(stop) for stop in DEFAULT_STOPWORDS}
