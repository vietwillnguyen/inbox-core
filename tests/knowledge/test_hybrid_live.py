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
from inbox_core.handlers import GenerationRequest, HandlerRequest, HandlerResult
from inbox_core.knowledge.hybrid import HybridRetriever
from inbox_core.knowledge.live import LiveKnowledge
from inbox_core.messages import HistoryTurn
from inbox_core.store.sqlalchemy import create_schema
from tests.helpers import bike_config, message
from tests.knowledge.test_hybrid import ENTRIES, FakeEmbedder, is_stale
from tests.test_handlers import CONFIG, decision, request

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


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_a_gateway_that_was_down_at_start_is_tried_again_once_a_minute() -> None:
    embedder = FakeEmbedder(fail=RuntimeError("the gateway is starting"))
    clock = Clock()
    live = LiveKnowledge(ENTRIES, (), embedder=embedder, clock=clock)
    assert live.vectors is not None
    assert len(live.vectors) == 0
    embedder.fail = None

    live.catch_up()  # under a minute after the start: no new call
    assert embedder.calls == [3]

    clock.now += 61
    live.catch_up()

    assert embedder.calls == [3, 3]
    assert len(live.vectors) == 3
    clock.now += 61
    live.catch_up()
    assert embedder.calls == [3, 3]  # nothing is missing any more


def test_a_model_change_behind_the_route_makes_the_running_service_embed_everything_again() -> None:
    embedder = FakeEmbedder()
    clock = Clock()
    live = LiveKnowledge(ENTRIES, (), embedder=embedder, clock=clock)
    assert live.vectors is not None
    embedder.served = "fake-embedding-2"

    HybridRetriever(live, floor=0.5).search("when are you open", limit=3)
    assert is_stale(live.vectors)
    clock.now += 61
    live.catch_up()

    assert not is_stale(live.vectors)
    assert embedder.calls == [3, 1, 3]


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


def test_the_embedder_reads_the_serving_model_from_the_gateways_header_not_the_group_name() -> None:
    """The real gateway (hosted_gateway_test.sh) answers model=<group> whatever serves it."""

    class Response(dict):  # type: ignore[type-arg]
        def __init__(self, model_name: str) -> None:
            super().__init__(model="embedding", data=[{"embedding": [1, 0]}])
            self._hidden_params = {
                "additional_headers": {"llm_provider-x-litellm-model-name": model_name}
            }

    def answer(model_name: str) -> Response:
        return Response(model_name)

    models = iter(["gemini/gemini-embedding-2", "gemini/gemini-embedding-3"])
    embedder = LiteLLMEmbedder(
        model="litellm_proxy/embedding", embedding=lambda **_: answer(next(models))
    )

    embedder.embed(["a question"])
    first = embedder.served
    embedder.embed(["a question"])

    assert (first, embedder.served) == ("gemini/gemini-embedding-2", "gemini/gemini-embedding-3")


def test_the_embedder_without_the_header_falls_back_to_the_response_model() -> None:
    embedder = LiteLLMEmbedder(
        model="litellm_proxy/embedding",
        embedding=lambda **_: {"model": "m-1", "data": [{"embedding": [1, 0]}]},
    )

    embedder.embed(["q"])

    assert embedder.served == "m-1"


def test_a_follow_up_no_keyword_backs_is_searched_again_with_the_question_it_follows() -> None:
    import dataclasses

    live = LiveKnowledge(ENTRIES, (), embedder=FakeEmbedder())
    generator = Writes()
    handler = default_handlers(bike_config(), live, generator, min_score=2.0).grounded("faq")
    assert handler is not None
    follow_up = dataclasses.replace(
        message("and on sunday?"),
        history=(HistoryTurn("customer", "when are you open"),),
    )

    handler.handle(HandlerRequest(message=follow_up, decision=decision(), config=CONFIG))

    # "and on sunday?" alone embeds next to storage; with the earlier question in front the
    # keyword list votes for the hours entry and the embedding list agrees.
    assert generator.given[0] == "QCW-01"
