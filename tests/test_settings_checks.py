"""The checks a draft passes before it is published.

Intent: the captain chose ``publish_checks`` = by_risk (code checks always, the
client's known questions for every change) and later decided the golden set
(executive recall 100 percent, groundedness 90 percent or more) is an optional
test an administrator may run first. The plan's builder notes name what
"answers more": a looser price rule, a new money topic, a lower threshold or
minimum score, fewer approval categories and whole-knowledge answering. The
captain then chose that the golden cases be kept with each settings version, so
the test runs the draft's own cases and a draft that moves a category can carry
its cases with it. Last, the captain asked that checks grow with risk: "golden
set before the assistant answers more", so a change that widens is published
only once the golden set passes, and one that widens nothing stays instant.
"""

from __future__ import annotations

import copy
import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any, cast

import pytest

from inbox_core.chatwoot.app import default_handlers
from inbox_core.chatwoot.live import RegistryHandler
from inbox_core.config import ClientConfig, ConfigError, read_config_mapping
from inbox_core.evals.golden import GoldenCase, load_golden_set, read_golden_cases
from inbox_core.evals.judge import Judge, Verdict
from inbox_core.examples.demo import (
    EXAMPLE_DIR,
    example_knowledge,
    example_retriever,
)
from inbox_core.handlers import ExtractiveGenerator, Handler
from inbox_core.knowledge import KnowledgeEntry
from inbox_core.messages import IncomingMessage
from inbox_core.settings_checks import (
    answer_checks_of,
    check_code,
    check_draft,
    check_golden,
    widened_by,
)
from inbox_core.triage import TriageClassifier, TriageSignals
from inbox_core.trial import Trial

GOLDEN = EXAMPLE_DIR / "golden.toml"
QUESTION = "What time do you open on Wednesdays?"


def example() -> dict[str, Any]:
    return copy.deepcopy(dict(read_config_mapping(EXAMPLE_DIR / "client.toml")))


def config_of(mapping: Mapping[str, Any]) -> ClientConfig:
    return ClientConfig.from_mapping(mapping)


def golden() -> list[dict[str, Any]]:
    """The example's own golden set, as a settings version keeps it."""
    return cast("list[dict[str, Any]]", copy.deepcopy(list(read_golden_cases(GOLDEN))))


RESERVATION_CASES = (
    "reservation-en-cancel",
    "reservation-en-reserve",
    "reservation-es-change",
    "reservation-es-reserve",
)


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


def moved_with_its_cases() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """``reservation`` moved to the assistant, and its golden cases changed in the same draft.

    An answered case needs what the answer must mention; the example's
    knowledge says a loan is renewed once for another seven days.
    """
    cases = golden()
    for case in cases:
        if case["expected_category"] == "reservation":
            case["expected_tier"] = "auto_answer"
            case["must_mention"] = ["another seven days"]
    return category_widened(), cases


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
        mapping["delivery"]["daily_send_cap"] = 80
        mapping["delivery"]["max_bot_replies_per_conversation"] = 5
        assert widened_by(config_of(example()), config_of(mapping)) == (
            "triage.confidence_threshold",
            "delivery.mode sends more on its own",
            "delivery.daily_send_cap",
            "delivery.max_bot_replies_per_conversation",
        )

    def test_a_language_handed_back_from_a_person_to_the_assistant(self) -> None:
        before = example()
        before["triage"]["person_languages"] = ["es"]
        assert widened_by(config_of(before), config_of(example())) == (
            "triage.person_languages[es]",
        )
        assert widened_by(config_of(example()), config_of(before)) == ()

    def test_a_language_added_to_the_supported_ones_widens(self) -> None:
        after = example()
        after["triage"]["languages"]["fr"] = "French"
        assert widened_by(config_of(example()), config_of(after)) == ("triage.languages[fr]",)
        after["triage"]["person_languages"] = ["fr"]
        assert widened_by(config_of(example()), config_of(after)) == ()

    def test_a_language_removed_from_the_supported_ones_does_not_widen(self) -> None:
        before = example()
        before["triage"]["languages"]["fr"] = "French"
        assert widened_by(config_of(before), config_of(example())) == ()

    def test_the_catch_all_topic_going_from_a_person_to_the_assistant(self) -> None:
        # The plan: an existing client's catch-all stays with a person until an administrator
        # changes it, and that change is a widening one the golden test gates.
        after = example()
        for category in after["triage"]["categories"]:
            if category["name"] == after["triage"]["fallback_category"]:
                category["auto_answer"] = True
        assert widened_by(config_of(example()), config_of(after)) == (
            "triage.categories[other].auto_answer",
        )

    def test_a_topic_that_was_held_for_approval_and_is_now_answered_widens(self) -> None:
        # A file that held "faq" for approval loads it as a person; answering it again is wider.
        before = example()
        before["delivery"]["approval_categories"] = ["faq"]
        assert widened_by(config_of(before), config_of(example())) == (
            "triage.categories[faq].auto_answer",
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
        assert widened_by(priced("always_hand_off"), priced("published_prices_only")) == both
        assert widened_by(priced("published_prices_only"), priced("always_hand_off")) == ()
        # The retired setting is read as a person, so going from it to published prices widens.
        assert widened_by(priced("draft_for_approval"), priced("published_prices_only")) == both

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


class TestGoldenSetByRisk:
    def run(self, mapping: dict[str, Any], runtime: Runtime) -> Any:
        return check_draft(mapping, live=config_of(example()), runtime=runtime, golden=golden())

    def golden(self, mapping: dict[str, Any], runtime: Runtime, cases: Any = None) -> Any:
        """The optional test on its own, as the background run scores it."""
        cases = golden() if cases is None else cases
        config, _ = check_code(mapping, runtime, cases)
        assert config is not None
        return check_golden(config, runtime, cases)

    def test_a_publish_runs_the_code_and_the_known_questions_but_not_the_golden_set(
        self, runtime: Runtime
    ) -> None:
        config, report = self.run(with_question(widened()), runtime)
        assert config is not None
        assert report.passed
        assert report.golden_required
        assert [(r.name, r.status) for r in report.results] == [
            ("code", "passed"),
            ("known_questions", "passed"),
            ("quick_replies", "skipped"),
            ("golden_set", "skipped"),
        ]
        assert runtime.asked == [QUESTION]

    def test_a_narrowing_change_does_not_require_the_golden_set(self, runtime: Runtime) -> None:
        _, report = self.run(narrowed(), runtime)
        assert not report.golden_required
        assert report.as_data()["golden_required"] is False

    def test_asked_for_it_scores_the_golden_set(self, runtime: Runtime) -> None:
        golden = self.golden(widened(), runtime)
        assert golden.status == "passed", golden
        assert "executive recall 100.0%" in golden.detail

    def test_a_missed_executive_message_fails_the_test(self, runtime: Runtime) -> None:
        executive = next(c for c in runtime.cases if c.is_executive)
        runtime.miss = frozenset({executive.id})
        golden = self.golden(widened(), runtime)
        assert golden.status == "failed"
        assert any("executive recall" in problem for problem in golden.problems)

    def test_answers_the_judge_finds_ungrounded_fail_the_test(self, runtime: Runtime) -> None:
        runtime.judge_passes = False
        assert any("groundedness" in p for p in self.golden(widened(), runtime).problems)

    def test_a_draft_with_no_golden_cases_is_told_so_when_it_asks(self, runtime: Runtime) -> None:
        result = self.golden(widened(), runtime, [])
        assert result.status == "failed"
        assert "no golden set" in result.detail

    def test_each_case_keeps_what_it_got_and_never_what_was_said(self, runtime: Runtime) -> None:
        """Intent: the Test page shows what the last run got beside each test, in words."""
        executive = next(c for c in runtime.cases if c.is_executive)
        runtime.miss = frozenset({executive.id})
        result = self.golden(with_question(widened()), runtime)
        got = {row["id"]: row for row in result.cases}
        assert len(got) == len(runtime.cases) == 43
        missed = got[executive.id]
        assert (missed["topic"], missed["matched"], missed["ok"]) == ("other", False, False)
        assert [row["id"] for row in result.cases if not row["ok"]] == [executive.id]
        answerable = next(c for c in runtime.cases if c.is_answerable)
        assert got[answerable.id]["answer"] == "passed"
        assert got[executive.id].get("answer") is None
        assert result.answer_checks == ()
        said = " ".join(case.text for case in runtime.cases) + runtime.reply
        assert not any(
            isinstance(value, str) and value in said and len(value) > 20
            for row in result.cases
            for value in row.values()
        )

    def test_an_answer_the_judge_rejects_fails_its_row_not_the_others(
        self, runtime: Runtime
    ) -> None:
        runtime.judge_passes = False
        result = self.golden(widened(), runtime)
        rows = {row["id"]: row for row in result.cases}
        answerable = [c for c in runtime.cases if c.is_answerable]
        assert answerable
        assert all(rows[c.id]["answer"] == "failed" and not rows[c.id]["ok"] for c in answerable)
        sorting_only = [c for c in runtime.cases if not c.is_answerable]
        assert all(rows[c.id]["ok"] for c in sorting_only)

    def test_a_question_that_goes_to_a_person_is_a_failed_answer_check(
        self, runtime: Runtime
    ) -> None:
        runtime.outcome = "would_hand_off"
        runtime.reason = "low confidence"
        _, report = self.run(with_question(widened()), runtime)
        assert answer_checks_of(report) == ({"number": 1, "status": "failed"},)

    def test_a_test_run_does_not_ask_the_known_questions_again(self, runtime: Runtime) -> None:
        _, report = self.run(with_question(widened()), runtime)
        assert answer_checks_of(report) == ({"number": 1, "status": "passed"},)
        assert runtime.asked == [QUESTION]
        self.golden(with_question(widened()), runtime)
        assert runtime.asked == [QUESTION]

    def test_a_category_moved_without_its_cases_does_not_fit_the_test(
        self, runtime: Runtime
    ) -> None:
        result = self.golden(category_widened(), runtime)
        assert result.detail == "The golden set does not fit the draft."
        assert any("reservation" in problem for problem in result.problems)

    def test_a_category_moved_with_its_cases_in_the_same_draft_is_scored(
        self, runtime: Runtime
    ) -> None:
        mapping, cases = moved_with_its_cases()
        result = self.golden(mapping, runtime, cases)
        assert result.status == "passed", result
        assert result.detail.startswith("43 cases: executive recall 100.0%")


class TestGoldenFitInEveryReport:
    def test_a_publish_is_told_which_cases_a_moved_category_left_behind_and_is_not_refused(
        self, runtime: Runtime
    ) -> None:
        config, report = check_draft(
            category_widened(), live=config_of(example()), runtime=runtime, golden=golden()
        )
        assert config is not None
        assert report.passed
        golden_result = report.results[3]
        assert golden_result.status == "skipped"
        assert "4 of 43 golden cases do not fit the draft" in golden_result.detail
        fit = report.as_data()["golden_fit"]
        assert fit["fits"] is False
        left = {case["id"]: case for case in fit["cases"] if case["problems"]}
        assert sorted(left) == list(RESERVATION_CASES)
        assert {case["tier"] for case in left.values()} == {"auto_answer"}

    def test_a_draft_whose_cases_fit_says_so(self, runtime: Runtime) -> None:
        mapping, cases = moved_with_its_cases()
        _, report = check_draft(mapping, live=config_of(example()), runtime=runtime, golden=cases)
        assert "All 43 golden cases fit the draft." in report.results[3].detail
        assert report.as_data()["golden_fit"]["fits"] is True

    def test_a_draft_whose_code_checks_fail_reports_no_fit(self, runtime: Runtime) -> None:
        mapping = example()
        mapping["surprise"] = 1
        _, report = check_draft(
            mapping, live=config_of(example()), runtime=runtime, golden=golden()
        )
        assert report.golden_fit is None
        assert "golden_fit" not in report.as_data()


class TestCode:
    def check(self, mapping: dict[str, Any], runtime: Runtime, cases: Any = None) -> Any:
        return check_draft(
            mapping,
            live=config_of(example()),
            runtime=runtime,
            golden=golden() if cases is None else cases,
        )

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
        assert [r.status for r in report.results[1:]] == ["skipped", "skipped", "skipped"]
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

    def test_golden_cases_that_cannot_be_kept_with_a_version_are_refused_without_echoing(
        self, runtime: Runtime
    ) -> None:
        cases = golden()
        config, report = self.check(example(), runtime, [*cases, "not a table"])
        assert config is None
        assert report.results[0].detail == "The golden cases cannot be saved."
        assert report.results[0].problems == ("golden case 44 must be a table",)
        cases[0]["text"] = "my key is sk-" + "b2" * 20
        config, report = self.check(example(), runtime, cases)
        assert config is None
        assert report.results[0].problems[0].startswith("golden[0].text holds what looks like")
        assert "b2b2" not in " ".join(report.results[0].problems)


class TestKnownQuestions:
    def run(self, runtime: Runtime) -> Any:
        return check_draft(
            with_question(narrowed()),
            live=config_of(example()),
            runtime=runtime,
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


def quick_draft(buttons: list[dict[str, Any]], **table: Any) -> dict[str, Any]:
    mapping = example()
    mapping["quick_replies"] = {"buttons": buttons, **table}
    return mapping


def quick_result(mapping: dict[str, Any], runtime: Runtime) -> Any:
    _, report = check_draft(mapping, live=None, runtime=runtime)
    return next(r for r in report.results if r.name == "quick_replies")


class TestQuickRepliesCheck:
    """Intent (quick replies): the publish check needs a current entry for every button."""

    def test_a_draft_with_no_buttons_skips_the_check(self, runtime: Runtime) -> None:
        assert quick_result(example(), runtime).status == "skipped"

    def test_a_button_whose_entry_is_not_in_the_knowledge_fails(self, runtime: Runtime) -> None:
        draft = quick_draft([{"id": "ghost", "words": {"en": "Ghost"}, "entry": "NOPE"}])
        result = quick_result(draft, runtime)
        assert result.status == "failed"
        assert "NOPE" in result.problems[0]

    def test_a_button_whose_entry_has_expired_fails(self, runtime: Runtime) -> None:
        old = KnowledgeEntry("OLD", "Sale", "Ends soon.", expires=date(2020, 1, 1))
        runtime.knowledge = lambda: {"OLD": old}  # type: ignore[method-assign]
        result = quick_result(
            quick_draft([{"id": "sale", "words": {"en": "Sale"}, "entry": "OLD"}]), runtime
        )
        assert result.status == "failed"
        assert "expired" in result.problems[0]

    def test_a_missing_language_or_reply_only_warns(self, runtime: Runtime) -> None:
        result = quick_result(
            quick_draft([{"id": "where", "words": {"en": "Where"}, "entry": "TL-02"}]), runtime
        )
        assert result.status == "passed"
        assert "TL-02 has no 'es' reply" in result.detail
        assert "no words in 'es'" in result.detail

    def test_a_reply_stating_an_unlisted_fact_warns(self, runtime: Runtime) -> None:
        entry = KnowledgeEntry(
            "TL-01", "Hours", "Open 5pm to 8pm.", replies=(("en", "Open 9am to 6pm."),)
        )
        runtime.knowledge = lambda: {"TL-01": entry}  # type: ignore[method-assign]
        result = quick_result(
            quick_draft(
                [{"id": "hours", "words": {"en": "Hours", "es": "Horario"}, "entry": "TL-01"}]
            ),
            runtime,
        )
        assert result.status == "passed"
        assert "states a number that the entry does not" in result.detail

    def test_eleven_buttons_in_a_menu_fail_the_code_check(self, runtime: Runtime) -> None:
        many = [
            {"id": f"b{n}", "words": {"en": f"Button {n}"}, "entry": "TL-01", "in_welcome": True}
            for n in range(11)
        ]
        config, report = check_draft(quick_draft(many), live=None, runtime=runtime)
        assert config is None
        assert not report.passed
