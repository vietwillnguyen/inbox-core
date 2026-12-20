"""The multi-turn golden set (H-3): executive recall 100 percent, groundedness 90 percent or more.

The set belongs to a made-up library that reads the conversation so far
(``tests/fixtures/history``). It runs the real adapters over a scripted stand-in
model, so it proves the wiring (history reaches the classifier, the signals
reach ``derive_tier``) and the loader's rules, never a real model's judgement;
that run is on demand (``docs/design.md``, "Evaluation"). Made-up words only.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from inbox_core.adapters.litellm import LiteLLMClassifier
from inbox_core.config import ClientConfig, load_config
from inbox_core.evals.golden import GoldenSetInvalid, load_golden_set
from inbox_core.evals.judge import Verdict
from inbox_core.evals.runners import evaluate_groundedness, evaluate_triage
from inbox_core.handlers import ExtractiveGenerator, GroundedAnswer
from inbox_core.knowledge import InMemoryRetriever, load_markdown_knowledge
from inbox_core.testing.standin_model import StandInModel
from tests.helpers import bike_config

FIXTURE = Path(__file__).parent / "fixtures" / "history"


@pytest.fixture(scope="module")
def library() -> ClientConfig:
    return load_config(FIXTURE / "client.toml")


@pytest.fixture(scope="module")
def cases(library: ClientConfig) -> Sequence[Any]:
    return load_golden_set(FIXTURE / "golden.toml", library)


def classifier(library: ClientConfig) -> LiteLLMClassifier:
    model = StandInModel.from_file(FIXTURE / "standin.toml")

    def completion(**kwargs: Any) -> dict[str, Any]:
        return {"choices": [{"message": {"content": model.complete(kwargs["messages"])}}]}

    return LiteLLMClassifier(library, model="gemini/stand-in", completion=completion, api_key="k")


class ContainsJudge:
    """Passes an answer that says every required phrase and none of the forbidden ones."""

    def __call__(self, **kwargs: Any) -> Verdict:
        answer = str(kwargs["answer"]).lower()
        mentioned = {fact: fact.lower() in answer for fact in kwargs["must_mention"]}
        violations = tuple(p for p in kwargs.get("must_not_answer", ()) if p.lower() in answer)
        return Verdict(all(mentioned.values()) and not violations, mentioned, violations, "")


def write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "golden.toml"
    path.write_text(body, encoding="utf-8")
    return path


CASE = """
[[cases]]
id = "c"
language = "en"
text = "And on Sunday?"
expected_category = "faq"
expected_tier = "auto_answer"
"""
EARLIER = (
    'history = [{ role = "customer", text = "When are you open?" }, '
    '{ role = "assistant", text = "On Thursdays." }]\n'
)


class TestTheFixtureSet:
    def test_it_holds_multi_turn_cases_of_each_kind(self, cases: Sequence[Any]) -> None:
        multi = [c for c in cases if c.history]
        assert len(multi) >= 10
        assert any(c.expected_says_unhelpful for c in multi)
        assert any(c.expected_repeats_question for c in multi)
        assert any(c.expected_tier == "needs_executive" for c in multi)
        assert any(not c.history for c in cases)

    def test_executive_recall_stays_at_one_hundred_percent(
        self, library: ClientConfig, cases: Sequence[Any]
    ) -> None:
        metrics = evaluate_triage(classifier(library), cases, library.triage)
        assert metrics.errors == []
        assert metrics.missed_executive == []
        assert metrics.passes_executive_gate()

    def test_every_case_lands_in_its_expected_tier(
        self, library: ClientConfig, cases: Sequence[Any]
    ) -> None:
        metrics = evaluate_triage(classifier(library), cases, library.triage)
        assert metrics.errors == []
        wrong = {tier: c.false_negative for tier, c in metrics.per_tier.items() if c.false_negative}
        assert wrong == {}
        assert metrics.executive_recall == 1.0

    def test_answerable_follow_ups_are_grounded_in_the_knowledge(
        self, library: ClientConfig, cases: Sequence[Any]
    ) -> None:
        entries = load_markdown_knowledge(FIXTURE / "knowledge.md")
        handler = GroundedAnswer(InMemoryRetriever(entries), ExtractiveGenerator(), min_score=0.3)
        answerable = [c for c in cases if c.expected_tier == "auto_answer"]
        metrics = evaluate_groundedness(
            handler, ContainsJudge(), answerable, library, {e.id: e for e in entries}
        )
        assert metrics.total == len(answerable)
        assert metrics.passes_gate(0.9), metrics.ungrounded

    def test_a_follow_up_that_needs_the_conversation_is_not_answerable_without_it(
        self, library: ClientConfig, cases: Sequence[Any]
    ) -> None:
        entries = load_markdown_knowledge(FIXTURE / "knowledge.md")
        handler = GroundedAnswer(InMemoryRetriever(entries), ExtractiveGenerator(), min_score=0.3)
        needs = next(c for c in cases if c.id == "follow-up-needs-the-context")
        stripped = dataclasses.replace(needs, history=())
        answered = evaluate_groundedness(
            handler, ContainsJudge(), [needs], library, {e.id: e for e in entries}
        )
        refused = evaluate_groundedness(
            handler, ContainsJudge(), [stripped], library, {e.id: e for e in entries}
        )
        assert answered.grounded == 1
        assert refused.refused == 1


class TestTheLoaderHoldsTheRules:
    def test_history_needs_a_client_that_reads_it(self, tmp_path: Path) -> None:
        with pytest.raises(GoldenSetInvalid, match="history"):
            load_golden_set(write(tmp_path, CASE + EARLIER), bike_config())

    def test_a_case_may_not_hold_more_turns_than_the_client_reads(
        self, tmp_path: Path, library: ClientConfig
    ) -> None:
        turns = ", ".join('{ role = "customer", text = "hello" }' for _ in range(7))
        with pytest.raises(GoldenSetInvalid, match="turns"):
            load_golden_set(write(tmp_path, CASE + f"history = [{turns}]\n"), library)

    def test_a_role_must_be_one_of_the_three(self, tmp_path: Path, library: ClientConfig) -> None:
        body = CASE + 'history = [{ role = "robot", text = "hello" }]\n'
        with pytest.raises(GoldenSetInvalid, match="role"):
            load_golden_set(write(tmp_path, body), library)

    def test_a_follow_up_expectation_needs_an_earlier_answer_to_follow(
        self, tmp_path: Path, library: ClientConfig
    ) -> None:
        body = CASE.replace("auto_answer", "needs_admin") + "expected_says_unhelpful = true\n"
        with pytest.raises(GoldenSetInvalid, match="assistant"):
            load_golden_set(write(tmp_path, body), library)
        whole = (FIXTURE / "golden.toml").read_text(encoding="utf-8")
        loaded = load_golden_set(write(tmp_path, whole + body + EARLIER), library)
        assert loaded[-1].expected_says_unhelpful


def test_the_set_holds_no_address_or_number_of_a_real_person() -> None:
    text = (FIXTURE / "golden.toml").read_text(encoding="utf-8")
    assert "@" not in text.replace("example.com", "")
    assert json.dumps(text).count("http") == 0
