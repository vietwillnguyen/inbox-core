"""The checks a draft passes before it is published, by risk.

Intent: the captain chose ``publish_checks`` = by_risk: code checks always, the
client's known questions for every change, and the golden set as a dry run
(executive recall 100 percent, groundedness 90 percent or more) before any
change that lets the assistant answer more on its own; a client with no golden
set cannot widen. The plan's builder notes name what "answers more": a looser
price rule, a new money topic, a lower threshold or minimum score, fewer
approval categories and whole-knowledge answering.
"""

from __future__ import annotations

import copy
import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from inbox_core.chatwoot.app import default_handlers
from inbox_core.chatwoot.live import RegistryHandler
from inbox_core.config import ClientConfig, ConfigError, read_config_mapping
from inbox_core.evals.golden import GoldenCase, load_golden_set
from inbox_core.evals.judge import Judge, Verdict
from inbox_core.examples.demo import (
    EXAMPLE_DIR,
    example_knowledge,
    example_retriever,
)
from inbox_core.handlers import ExtractiveGenerator, Handler
from inbox_core.knowledge import KnowledgeEntry
from inbox_core.messages import IncomingMessage
from inbox_core.settings_checks import check_draft, widened_by
from inbox_core.triage import TriageClassifier, TriageSignals
from inbox_core.trial import Trial

GOLDEN = EXAMPLE_DIR / "golden.toml"
QUESTION = "What time do you open on Wednesdays?"


def example() -> dict[str, Any]:
    return copy.deepcopy(dict(read_config_mapping(EXAMPLE_DIR / "client.toml")))


def config_of(mapping: Mapping[str, Any]) -> ClientConfig:
    return ClientConfig.from_mapping(mapping)


class Golden:
    """Reports each golden case's expected signals, except for the ids it is told to miss."""

    name = "golden-fake"

    def __init__(self, cases: tuple[GoldenCase, ...], miss: frozenset[str] = frozenset()) -> None:
        self._by_text = {case.text: case for case in cases}
        self._miss = miss

    def classify(self, message: IncomingMessage) -> TriageSignals:
        case = self._by_text[message.text]
        signals = case.expected_signals()
        if case.id in self._miss:
            return dataclasses.replace(signals, category="other")
        return signals


@dataclass
class Runtime:
    """What a draft is tried with: the example's real handlers over made-up knowledge."""

    cases: tuple[GoldenCase, ...]
    judge_passes: bool = True
    build_error: Exception | None = None
    reply: str = "We are open on Wednesdays 5pm to 8pm."
    outcome: str = "would_send"
    reason: str = ""
    miss: frozenset[str] = frozenset()
    asked: list[str] = field(default_factory=list)

    def dry_build(self, config: ClientConfig) -> None:
        if self.build_error is not None:
            raise self.build_error

    def trial(self, config: ClientConfig, text: str) -> Trial:
        self.asked.append(text)
        return Trial(
            outcome=self.outcome,  # type: ignore[arg-type]
            mode="auto",
            mode_from="client",
            reply=self.reply,
            reason=self.reason,
        )

    def classifier(self, config: ClientConfig) -> TriageClassifier:
        return Golden(self.cases, self.miss)

    def handler(self, config: ClientConfig) -> Handler:
        registry = default_handlers(config, example_retriever(), ExtractiveGenerator())
        return RegistryHandler(registry)

    def judge(self, config: ClientConfig) -> Judge | None:
        passes = self.judge_passes

        def judge(**kwargs: Any) -> Verdict:
            return Verdict(passes, dict.fromkeys(kwargs["must_mention"], passes), (), "")

        return judge

    def knowledge(self) -> Mapping[str, KnowledgeEntry]:
        return {entry.id: entry for entry in example_knowledge()}


@pytest.fixture
def runtime() -> Runtime:
    return Runtime(load_golden_set(GOLDEN, config_of(example())))


def with_question(mapping: dict[str, Any]) -> dict[str, Any]:
    mapping["smoke"] = {"question": QUESTION, "answer_contains": ["Wednesdays"]}
    return mapping


def category_widened() -> dict[str, Any]:
    """The example with ``reservation`` answered by the assistant: more on its own."""
    mapping = example()
    for category in mapping["triage"]["categories"]:
        if category["name"] == "reservation":
            category["auto_answer"] = True
    return mapping


def widened() -> dict[str, Any]:
    """The example answering at a lower confidence: more on its own, the golden set still fits."""
    mapping = example()
    mapping["triage"]["confidence_threshold"] = 0.5
    return mapping


def narrowed() -> dict[str, Any]:
    mapping = example()
    mapping["delivery"]["daily_send_cap"] = 10
    return mapping


class TestWhatWidens:
    def test_a_category_the_assistant_may_answer(self) -> None:
        assert widened_by(config_of(example()), config_of(category_widened())) == (
            "triage.categories[reservation].auto_answer",
        )

    def test_a_narrower_or_equal_change_widens_nothing(self) -> None:
        assert widened_by(config_of(example()), config_of(narrowed())) == ()
        assert widened_by(config_of(example()), config_of(example())) == ()

    def test_each_way_to_send_more_on_its_own_is_named(self) -> None:
        mapping = example()
        mapping["triage"]["confidence_threshold"] = 0.4
        mapping["delivery"]["mode"] = "auto"
        mapping["delivery"]["auto_languages"] = ["en", "es"]
        mapping["delivery"]["daily_send_cap"] = 80
        mapping["delivery"]["max_bot_replies_per_conversation"] = 5
        assert widened_by(config_of(example()), config_of(mapping)) == (
            "triage.confidence_threshold",
            "delivery.auto_languages[es]",
            "delivery.mode sends more on its own",
            "delivery.daily_send_cap",
            "delivery.max_bot_replies_per_conversation",
        )

    def test_a_category_no_longer_held_for_approval(self) -> None:
        before = example()
        before["delivery"]["approval_categories"] = ["faq"]
        assert widened_by(config_of(before), config_of(example())) == (
            "delivery.approval_categories[faq]",
        )

    def test_a_second_money_topic_when_one_already_exists(self) -> None:
        before = example()
        before["triage"]["published_money_topics"] = ["how to give from abroad"]
        after = copy.deepcopy(before)
        after["triage"]["published_money_topics"].append("what a donation covers")
        assert widened_by(config_of(before), config_of(after)) == ("triage.published_money_topics",)
        assert widened_by(config_of(after), config_of(before)) == ()

    def test_a_looser_price_rule_in_every_direction_that_answers_more(self) -> None:
        def priced(rule: str) -> ClientConfig:
            mapping = example()
            mapping["triage"]["prices"] = rule
            return config_of(mapping)

        both = ("triage.prices",)
        assert widened_by(priced("always_hand_off"), priced("draft_for_approval")) == both
        assert widened_by(priced("draft_for_approval"), priced("published_prices_only")) == both
        assert widened_by(priced("published_prices_only"), priced("draft_for_approval")) == ()
        assert widened_by(priced("draft_for_approval"), priced("always_hand_off")) == ()

    def test_a_lower_minimum_score_against_the_services_own_default_when_unset(self) -> None:
        def scored(value: float | None) -> ClientConfig:
            mapping = example()
            if value is not None:
                mapping["knowledge"] = {"min_score": value}
            return config_of(mapping)

        assert widened_by(scored(3.0), scored(1.0)) == ("knowledge.min_score",)
        assert widened_by(scored(None), scored(1.0)) == ("knowledge.min_score",)
        assert widened_by(scored(1.0), scored(None)) == ()
        assert widened_by(scored(1.0), scored(3.0)) == ()

    def test_whole_knowledge_answering(self) -> None:
        whole = example()
        whole["knowledge"] = {"answering": "whole"}
        assert widened_by(config_of(example()), config_of(whole)) == ("knowledge.answering",)
        assert widened_by(config_of(whole), config_of(example())) == ()

    def test_removing_an_override_so_that_a_higher_mode_applies(self) -> None:
        before = example()
        before["delivery"]["mode"] = "auto"
        before["delivery"]["inboxes"] = {"12": "off"}
        before["delivery"]["channels"] = {"email": "draft"}
        without_inbox = copy.deepcopy(before)
        del without_inbox["delivery"]["inboxes"]
        without_channel = copy.deepcopy(before)
        del without_channel["delivery"]["channels"]
        assert widened_by(config_of(before), config_of(without_inbox)) == (
            "delivery.inboxes.12 sends more on its own",
        )
        assert widened_by(config_of(before), config_of(without_channel)) == (
            "delivery.channels.email sends more on its own",
        )

    def test_a_new_inbox_override_is_judged_against_its_own_channel_not_the_general_mode(
        self,
    ) -> None:
        before = example()
        before["delivery"]["mode"] = "auto"
        before["delivery"]["channels"] = {"email": "off"}
        after = copy.deepcopy(before)
        after["delivery"]["inboxes"] = {"3": "draft"}
        # Draft is below the general mode (auto) but above what email had (off).
        assert widened_by(config_of(before), config_of(after)) == (
            "delivery.inboxes.3 sends more on its own",
        )

    def test_an_inbox_override_below_every_channel_it_could_be_in_widens_nothing(self) -> None:
        before = example()
        before["delivery"]["mode"] = "draft"
        after = copy.deepcopy(before)
        after["delivery"]["inboxes"] = {"3": "off"}
        assert widened_by(config_of(before), config_of(after)) == ()


class TestByRisk:
    def run(self, mapping: dict[str, Any], runtime: Runtime) -> Any:
        return check_draft(
            mapping,
            live=config_of(example()),
            runtime=runtime,
            golden=GOLDEN,
        )

    def test_a_narrowing_change_runs_the_code_and_the_known_questions_only(
        self, runtime: Runtime
    ) -> None:
        config, report = self.run(with_question(narrowed()), runtime)
        assert config is not None
        assert report.passed
        assert [(r.name, r.status) for r in report.results] == [
            ("code", "passed"),
            ("known_questions", "passed"),
            ("golden_set", "skipped"),
        ]
        assert runtime.asked == [QUESTION]

    def test_a_widening_change_scores_the_golden_set(self, runtime: Runtime) -> None:
        _, report = self.run(widened(), runtime)
        golden = report.results[2]
        assert report.golden_required
        assert golden.status == "passed", golden
        assert "executive recall 100.0%" in golden.detail

    def test_a_missed_executive_message_refuses_the_widening(self, runtime: Runtime) -> None:
        executive = next(c for c in runtime.cases if c.is_executive)
        runtime.miss = frozenset({executive.id})
        _, report = self.run(widened(), runtime)
        golden = report.results[2]
        assert not report.passed
        assert golden.status == "failed"
        assert any("executive recall" in problem for problem in golden.problems)

    def test_answers_the_judge_finds_ungrounded_refuse_the_widening(self, runtime: Runtime) -> None:
        runtime.judge_passes = False
        _, report = self.run(widened(), runtime)
        assert not report.passed
        assert any("groundedness" in p for p in report.results[2].problems)

    def test_a_client_with_no_golden_set_cannot_widen(
        self, runtime: Runtime, tmp_path: Path
    ) -> None:
        _, report = check_draft(
            widened(),
            live=config_of(example()),
            runtime=runtime,
            golden=tmp_path / "missing.toml",
        )
        assert not report.passed
        assert "no golden set" in report.results[2].detail

    def test_a_client_with_no_golden_set_can_still_narrow(
        self, runtime: Runtime, tmp_path: Path
    ) -> None:
        _, report = check_draft(
            narrowed(),
            live=config_of(example()),
            runtime=runtime,
            golden=None,
        )
        assert report.passed

    def test_a_category_widening_needs_a_golden_set_written_for_it(self, runtime: Runtime) -> None:
        _, report = self.run(category_widened(), runtime)
        assert not report.passed
        assert report.results[2].detail == "The golden set does not fit the draft."
        assert any("reservation" in problem for problem in report.results[2].problems)


class TestCode:
    def check(self, mapping: dict[str, Any], runtime: Runtime) -> Any:
        return check_draft(mapping, live=config_of(example()), runtime=runtime, golden=GOLDEN)

    def test_an_invalid_draft_is_refused_with_the_settings_to_fix_and_nothing_else_runs(
        self, runtime: Runtime
    ) -> None:
        mapping = example()
        mapping["triage"]["confidence_threshold"] = 7
        mapping["surprise"] = 1
        config, report = self.check(mapping, runtime)
        assert config is None
        assert not report.passed
        assert len(report.results[0].problems) >= 2
        assert [r.status for r in report.results[1:]] == ["skipped", "skipped"]
        assert runtime.asked == []

    def test_a_secret_is_refused_without_echoing_it(self, runtime: Runtime) -> None:
        mapping = example()
        mapping["notifications"] = {"password": "hunter2-hunter2"}
        config, report = self.check(mapping, runtime)
        assert config is None
        assert "hunter2" not in " ".join(report.results[0].problems)

    def test_a_draft_that_does_not_build_is_refused(self, runtime: Runtime) -> None:
        runtime.build_error = ConfigError(["history.turns needs a history token"])
        config, report = self.check(example(), runtime)
        assert config is None
        assert report.results[0].problems == ("history.turns needs a history token",)

    def test_a_build_failure_names_only_its_type(self, runtime: Runtime) -> None:
        runtime.build_error = RuntimeError("provider said: key AIzaSecretSecretSecret")
        _, report = self.check(example(), runtime)
        assert report.results[0].problems == ("build failed (RuntimeError)",)


class TestKnownQuestions:
    def run(self, runtime: Runtime) -> Any:
        return check_draft(
            with_question(narrowed()),
            live=config_of(example()),
            runtime=runtime,
            golden=None,
        )[1].results[1]

    def test_a_reply_missing_a_phrase_fails(self, runtime: Runtime) -> None:
        runtime.reply = "We are open some days."
        result = self.run(runtime)
        assert result.status == "failed"
        assert "Wednesdays" not in " ".join(result.problems)

    def test_a_question_that_goes_to_a_person_fails(self, runtime: Runtime) -> None:
        runtime.outcome, runtime.reply, runtime.reason = "would_hand_off", "", "low confidence"
        assert self.run(runtime).status == "failed"

    def test_with_delivery_off_the_question_cannot_be_answered_and_is_skipped(
        self, runtime: Runtime
    ) -> None:
        runtime.outcome, runtime.reply, runtime.reason = (
            "would_hand_off",
            "",
            "delivery is off",
        )
        assert self.run(runtime).status == "skipped"
