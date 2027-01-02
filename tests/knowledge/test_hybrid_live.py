"""Vectors in live knowledge, the hybrid handler and the gateway embedder.

Intent: INC-277's approved plan, part build-hybrid-search - vectors live in memory, built at
start, rebuilt when the model changes, one added at each approved-answer save; a hybrid passage
is used even though its fused score is below min_score; embeddings go through a gateway route.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine

from inbox_core.adapters.litellm import LiteLLMEmbedder
from inbox_core.approved_answers import ApprovedAnswer, SqlAlchemyApprovedAnswers
from inbox_core.chatwoot.app import default_handlers
from inbox_core.handlers import GenerationRequest, HandlerResult
from inbox_core.knowledge.live import LiveKnowledge
from inbox_core.store.sqlalchemy import create_schema
from tests.helpers import bike_config
from tests.knowledge.test_hybrid import ENTRIES, FakeEmbedder
from tests.test_handlers import request

NEW = ApprovedAnswer(
    "approved-1",
    "Puncture repair",
    (),
    "Closed on bank holidays.",
    None,
    "chatwoot-user:5",
    datetime(2026, 5, 1, tzinfo=UTC),
)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    built = create_engine(f"sqlite:///{tmp_path / 'service.db'}")
    create_schema(built)
    yield built
    built.dispose()


def test_start_embeds_every_entry_once_and_a_save_embeds_only_the_new_one(engine: Engine) -> None:
    embedder = FakeEmbedder()
    versions = SqlAlchemyApprovedAnswers(engine)
    live = LiveKnowledge(ENTRIES, (), answers=versions, embedder=embedder)
    assert embedder.calls == [3]

    versions.save([NEW], base=0, next_id=2, author="Dana", note="", source="manual")
    live.catch_up()

    assert embedder.calls == [3, 1]
    assert live.vectors is not None
    assert len(live.vectors) == 4


def test_a_gateway_outage_at_start_or_save_does_not_fail_either(engine: Engine) -> None:
    embedder = FakeEmbedder(fail=RuntimeError("down"))
    versions = SqlAlchemyApprovedAnswers(engine)
    live = LiveKnowledge(ENTRIES, (), answers=versions, embedder=embedder)

    versions.save([NEW], base=0, next_id=2, author="Dana", note="", source="manual")
    live.catch_up()

    assert live.number == 1
    assert "approved-1" in live.by_id()


def test_a_different_embedding_model_rebuilds_every_vector() -> None:
    first = FakeEmbedder()
    live = LiveKnowledge(ENTRIES, (), embedder=first)
    second = FakeEmbedder()
    second.model = "fake-embedding-2"

    live.use_embedder(second)
    live.use_embedder(second)

    assert first.calls == [3]
    assert second.calls == [3]


def test_no_embedding_model_means_keyword_retrieval_as_before() -> None:
    live = LiveKnowledge(ENTRIES, ())

    assert live.vectors is None
    assert live.view().vectors is None


class Writes:
    name = "writes"

    def __init__(self) -> None:
        self.given: list[str] = []

    def generate(self, request: GenerationRequest) -> str:
        self.given = [p.entry.id for p in request.passages]
        return "Repairs take one hour."


def test_a_hybrid_passage_under_min_score_is_still_given_to_the_generator() -> None:
    live = LiveKnowledge(ENTRIES, (), embedder=FakeEmbedder())
    generator = Writes()
    handlers = default_handlers(bike_config(), live, generator, min_score=2.0)
    handler = handlers.grounded("faq")
    assert handler is not None

    result = handler.handle(request("my tyre keeps going flat"))

    # BM25 finds nothing for this question, so keyword retrieval would hand it to a person.
    assert generator.given[0] == "QCW-03"
    assert isinstance(result, HandlerResult)
    assert result.code != "low_score"


def test_the_embedder_sends_one_gateway_call_with_tags_and_no_visitor_text_in_them() -> None:
    sent: list[dict[str, Any]] = []

    def fake(**kwargs: Any) -> dict[str, Any]:
        sent.append(kwargs)
        return {"data": [{"embedding": [3, 4]}, {"embedding": [1, 0]}]}

    embedder = LiteLLMEmbedder(
        model="litellm_proxy/embedding",
        embedding=fake,
        api_base="http://gateway.example:4000",
        api_key="k",
        client_id="quillmoor",
    )

    assert embedder.embed(["one entry", "another"]) == [[3.0, 4.0], [1.0, 0.0]]
    embedder.embed(["a question"])

    assert sent[0]["model"] == "litellm_proxy/embedding"
    assert sent[0]["input"] == ["one entry", "another"]
    assert sent[0]["api_base"] == "http://gateway.example:4000"
    assert sent[0]["extra_body"] == {
        "metadata": {"tags": ["client:quillmoor", "purpose:embedding"]}
    }
    assert sent[0]["timeout"] == 60.0
    assert sent[1]["timeout"] == 3.0
