"""The service answers a casual question by hybrid search when an embedding model is set.

Intent: INC-277's shape "default" - the retrieval answering setting becomes hybrid, with no
opt-in beyond an embedding model; the embedding call failing leaves today's keyword answers.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest

from inbox_core.examples.demo import example_knowledge
from tests.chatwoot.conftest import Stack, build_stack

QUESTION = "need to get at my gutters?"  # no word of it is in the Brambleford knowledge
LADDERS = "Ladders are lent for up to three days rather than seven"


class ShelfEmbedder:
    """One axis per entry; a question about gutters is a question about ladders."""

    model = "fake-embedding-1"
    served = "fake-embedding-1"

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self._titles = [entry.title for entry in example_knowledge()]

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if self.fail:
            raise TimeoutError("the gateway did not answer")
        vectors = []
        for text in texts:
            first = text.split("\n")[0]
            axis = self._titles.index("Ladders" if first == QUESTION else first)
            vectors.append([1.0 if i == axis else 0.0 for i in range(len(self._titles))])
        return vectors


def reply_to(stack: Stack) -> str:
    stack.visitor_says(10, 200, QUESTION)
    return "\n".join(stack.chatwoot.public_messages(10))


@pytest.fixture
def hybrid(tmp_path: Path) -> Iterator[Stack]:
    built = build_stack(tmp_path, embedder=ShelfEmbedder())
    yield built
    built.parts.store.close()


def test_a_casual_question_no_keyword_matches_is_answered_from_the_embedding_list(
    hybrid: Stack,
) -> None:
    assert reply_to(hybrid).startswith(LADDERS)


def test_without_an_embedding_model_the_same_question_is_not_answered(tmp_path: Path) -> None:
    stack = build_stack(tmp_path)
    try:
        assert LADDERS not in reply_to(stack)
    finally:
        stack.parts.store.close()


def test_a_failing_embedding_call_leaves_a_keyword_answerable_question_answered(
    tmp_path: Path,
) -> None:
    embedder = ShelfEmbedder()
    stack = build_stack(tmp_path, embedder=embedder)
    embedder.fail = True  # every entry was embedded at start; now each question's call times out
    try:
        stack.visitor_says(10, 200, "When are you open on Saturday?")
        (reply,) = stack.chatwoot.public_messages(10)
        assert reply.startswith("The library is open on Wednesdays")
        assert [r.reason_code for r in stack.audit.records] != ["retrieval_failed"]
    finally:
        stack.parts.store.close()
