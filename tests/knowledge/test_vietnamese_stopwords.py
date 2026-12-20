"""Vietnamese function words do not decide which entry answers."""

from __future__ import annotations

import pytest

from inbox_core.knowledge import DEFAULT_STOPWORDS, InMemoryRetriever, KnowledgeEntry, fold

ENTRIES = (
    KnowledgeEntry("hours", "Giờ mở cửa", "Thư viện mở cửa vào chiều thứ Bảy hằng tuần."),
    KnowledgeEntry("books", "Tặng sách", "Bạn có thể tặng sách thiếu nhi cho thư viện."),
    # Dense with the function words a polite question carries, and about nothing.
    KnowledgeEntry(
        "chatter",
        "Lời chào",
        "Các bạn của mình cho các bạn, các bạn cho mình, của các bạn và của mình.",
    ),
)


@pytest.mark.parametrize(
    "query",
    [
        "Các bạn cho mình hỏi thư viện mở cửa khi nào",
        "cac ban cho minh hoi thu vien mo cua khi nao",
    ],
)
def test_function_words_do_not_decide_the_ranking(query: str) -> None:
    found = InMemoryRetriever(ENTRIES).search(query, limit=1)
    assert [passage.entry.id for passage in found] == ["hours"]


def test_a_question_of_function_words_alone_finds_nothing() -> None:
    assert InMemoryRetriever(ENTRIES).search("Các bạn không ạ", limit=3) == []


def test_function_words_add_no_score() -> None:
    retriever = InMemoryRetriever(ENTRIES)
    plain = retriever.search("tặng sách thiếu nhi", limit=3)
    padded = retriever.search("các bạn của mình cho tặng sách thiếu nhi", limit=3)
    assert [(p.entry.id, p.score) for p in padded] == [(p.entry.id, p.score) for p in plain]


@pytest.mark.parametrize("word", ["đâu", "khi", "nào", "đã", "nhà", "gì"])
def test_question_words_and_names_are_kept_as_search_terms(word: str) -> None:
    assert fold(word) not in {fold(stop) for stop in DEFAULT_STOPWORDS}


@pytest.mark.parametrize("word", ["tôi", "từ", "có", "mã", "đang", "và", "tại", "về", "trong"])
def test_words_that_fold_into_content_words_are_kept_as_search_terms(word: str) -> None:
    assert fold(word) not in {fold(stop) for stop in DEFAULT_STOPWORDS}
