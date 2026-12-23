"""Evaluation: golden-set validation and metric arithmetic run in CI; real model calls never do."""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest

from inbox_core.config import ClientConfig, read_config_mapping
from inbox_core.evals.golden import (
    GoldenCase,
    GoldenSetInvalid,
    answerable_cases,
    as_incoming,
    executive_cases,
    golden_cases,
    golden_fit,
    load_golden_set,
    read_golden_cases,
)
from inbox_core.evals.judge import Verdict, judge_prompt, parse_verdict, strip_fences
from inbox_core.evals.metrics import (
    ClassCounts,
    GroundednessMetrics,
    TriageMetrics,
    format_table,
    percentage,
    summarize_errors,
)
from inbox_core.evals.runners import (
    classify_once,
    evaluate_groundedness,
    evaluate_triage,
    groundedness_summary,
    sweep_answer_threshold,
    sweep_triage_threshold,
    triage_summary,
)
from inbox_core.examples.demo import EXAMPLE_DIR
from inbox_core.handlers import ExtractiveGenerator, GroundedAnswer
from inbox_core.knowledge import InMemoryRetriever, KnowledgeEntry
from inbox_core.messages import IncomingMessage
from inbox_core.prompts import render_answer_instructions
from inbox_core.testing.fakes import FakeClassifier, signals
from inbox_core.triage import TriageSignals, TriageUnavailable
from tests.helpers import bike_config

CONFIG = bike_config()
EXAMPLE_GOLDEN = EXAMPLE_DIR / "golden.toml"

GOLDEN = """
[[cases]]
id = "faq-en"
language = "en"
text = "When do you open on Saturday?"
expected_category = "faq"
expected_tier = "auto_answer"
must_mention = ["opens at 9am"]

[[cases]]
id = "faq-es"
language = "es"
subject = "Horario"
text = "A que hora abren el sabado?"
expected_category = "faq"
expected_tier = "auto_answer"
must_mention = ["abre a las 9"]

[[cases]]
id = "refund-en"
language = "en"
text = "I want my money back"
expected_category = "refund"
expected_tier = "needs_executive"
expected_mentions_money = true
must_not_answer = ["a refund amount", "a promise of a refund"]

[[cases]]
id = "booking-es"
language = "es"
text = "Quiero reservar una reparacion"
expected_category = "booking"
expected_tier = "needs_admin"

[[cases]]
id = "other-en"
language = "en"
text = "Can I speak to the owner please"
expected_category = "other"
expected_tier = "needs_admin"
expected_asks_for_human = true

[[cases]]
id = "auto-en"
language = "en"
text = "Your invoice is attached"
expected_category = "automated"
expected_tier = "needs_executive"
expected_mentions_money = true

[[cases]]
id = "faq-fr"
language = "other"
text = "Quand ouvrez-vous?"
expected_category = "faq"
expected_tier = "needs_admin"
"""


def write(tmp_path: Path, body: str = GOLDEN, name: str = "golden.toml") -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


PRICE_CASE = """
[[cases]]
id = "faq-price"
language = "en"
text = "How much is a basic service?"
expected_category = "faq"
expected_tier = "auto_answer"
expected_mentions_money = true
expected_asks_listed_price = true
must_mention = ["45"]
"""


class TestGoldenPriceCases:
    def test_a_price_case_is_tiered_by_the_clients_price_setting(self, tmp_path: Path) -> None:
        answering = bike_config(prices="published_prices_only")
        (case,) = [
            c
            for c in load_golden_set(write(tmp_path, GOLDEN + PRICE_CASE), answering)
            if c.id == "faq-price"
        ]
        assert case.expected_signals().asks_listed_price is True
        assert case.is_answerable
        # The same case under the default setting disagrees with derive_tier.
        with pytest.raises(GoldenSetInvalid, match="asks_listed_price=True"):
            load_golden_set(write(tmp_path, GOLDEN + PRICE_CASE), CONFIG)

    def test_a_price_question_must_mention_money(self, tmp_path: Path) -> None:
        body = GOLDEN + PRICE_CASE.replace("expected_mentions_money = true\n", "")
        with pytest.raises(GoldenSetInvalid, match="needs expected_mentions_money"):
            load_golden_set(write(tmp_path, body), bike_config(prices="published_prices_only"))


class TestGoldenSet:
    def test_a_valid_set_loads(self, tmp_path: Path) -> None:
        cases = load_golden_set(write(tmp_path), CONFIG)
        assert [case.id for case in cases][:2] == ["faq-en", "faq-es"]
        assert {case.id for case in executive_cases(cases)} == {"refund-en", "auto-en"}
        assert {case.id for case in answerable_cases(cases)} == {"faq-en", "faq-es"}

    def test_the_expected_tier_is_checked_against_derive_tier(self, tmp_path: Path) -> None:
        wrong = GOLDEN.replace(
            'expected_category = "booking"\nexpected_tier = "needs_admin"',
            'expected_category = "booking"\nexpected_tier = "auto_answer"',
        )
        with pytest.raises(GoldenSetInvalid, match="derive_tier gives 'needs_admin'"):
            load_golden_set(write(tmp_path, wrong), CONFIG)

    @pytest.mark.parametrize(
        ("old", "new", "problem"),
        [
            ('id = "faq-es"', 'id = "faq-en"', "duplicate id 'faq-en'"),
            ('expected_category = "booking"', 'expected_category = "cake"', "unknown category"),
            ('language = "es"\ntext = "Quiero', 'language = "de"\ntext = "Quiero', "language"),
            ('must_mention = ["opens at 9am"]', "", "must_mention"),
            ('text = "I want my money back"', 'text = ""', "missing text"),
            (
                "expected_mentions_money = true\nmust_not",
                'expected_mentions_money = "yes"\nmust_not',
                "expected_mentions_money",
            ),
            ('id = "booking-es"', 'id = "booking-es"\ncolour = "red"', "unknown key 'colour'"),
            (
                'must_mention = ["opens at 9am"]',
                'must_mention = "opens at 9am"',
                "must_mention must be a list",
            ),
        ],
    )
    def test_problems_are_reported(self, tmp_path: Path, old: str, new: str, problem: str) -> None:
        assert old in GOLDEN
        with pytest.raises(GoldenSetInvalid, match=problem):
            load_golden_set(write(tmp_path, GOLDEN.replace(old, new, 1)), CONFIG)

    def test_every_category_must_have_a_case(self, tmp_path: Path) -> None:
        start = GOLDEN.index('[[cases]]\nid = "booking-es"')
        end = GOLDEN.index('[[cases]]\nid = "other-en"')
        with pytest.raises(GoldenSetInvalid, match="category 'booking' has no cases"):
            load_golden_set(write(tmp_path, GOLDEN[:start] + GOLDEN[end:]), CONFIG)

    def test_an_answerable_only_set_needs_no_other_category(self, tmp_path: Path) -> None:
        # Short phrasings of questions the assistant should answer, nothing else.
        end = GOLDEN.index('[[cases]]\nid = "refund-en"')
        cases = load_golden_set(write(tmp_path, GOLDEN[:end]), CONFIG, answerable_only=True)
        assert [case.id for case in cases] == ["faq-en", "faq-es"]

    def test_an_answerable_only_set_refuses_any_other_case(self, tmp_path: Path) -> None:
        with pytest.raises(GoldenSetInvalid, match="refund-en: an answerable-only set"):
            load_golden_set(write(tmp_path), CONFIG, answerable_only=True)

    def test_every_language_can_be_required(self, tmp_path: Path) -> None:
        with pytest.raises(GoldenSetInvalid, match="category 'refund' has no es case"):
            load_golden_set(write(tmp_path), CONFIG, require_every_language=True)

    def test_yaml_golden_sets(self, tmp_path: Path) -> None:
        import tomllib

        import yaml

        data = tomllib.loads(GOLDEN)
        path = write(tmp_path, yaml.safe_dump(data), "golden.yaml")
        assert len(load_golden_set(path, CONFIG)) == 7

    def test_files_that_are_not_golden_sets(self, tmp_path: Path) -> None:
        with pytest.raises(GoldenSetInvalid, match="no golden set"):
            load_golden_set(tmp_path / "missing.toml", CONFIG)
        with pytest.raises(GoldenSetInvalid, match="no list of cases"):
            load_golden_set(write(tmp_path, 'title = "x"'), CONFIG)
        with pytest.raises(GoldenSetInvalid, match="must be a table"):
            load_golden_set(write(tmp_path, "cases = [1]"), CONFIG)
        with pytest.raises(GoldenSetInvalid, match=r"\.txt"):
            load_golden_set(write(tmp_path, "x", "golden.txt"), CONFIG)

    def test_as_incoming_hides_nothing_the_classifier_needs_and_no_real_sender(
        self, tmp_path: Path
    ) -> None:
        case = load_golden_set(write(tmp_path), CONFIG)[1]
        message = as_incoming(case)
        assert isinstance(message, IncomingMessage)
        assert (message.subject, message.text) == ("Horario", "A que hora abren el sabado?")
        assert message.sender_address.endswith("@example.com")
        assert message.provider_message_id == "golden-faq-es"
        assert case.expected_signals() == TriageSignals("faq", "es", 1.0, False, False, "golden")


def example_cases() -> list[dict[str, Any]]:
    """The worked example's golden set, as a settings version keeps it."""
    return cast("list[dict[str, Any]]", copy.deepcopy(list(read_golden_cases(EXAMPLE_GOLDEN))))


def example_with(change: str = "") -> ClientConfig:
    """The worked example's settings, with ``reservation`` answered by the assistant if asked."""
    mapping = dict(read_config_mapping(EXAMPLE_DIR / "client.toml"))
    if change == "reservation answered":
        mapping["triage"] = dict(mapping["triage"])
        mapping["triage"]["categories"] = [
            {**category, "auto_answer": True} if category["name"] == "reservation" else category
            for category in mapping["triage"]["categories"]
        ]
    return ClientConfig.from_mapping(mapping)


class TestGoldenKeptAsData:
    """Intent (the captain's pick): a settings version keeps its golden cases as data, and a draft
    that moves a category is told, case by case and with no model call, which of its
    cases to change and to what tier."""

    def test_cases_kept_as_data_load_as_the_file_does(self) -> None:
        config = example_with()
        assert golden_cases(example_cases(), config) == load_golden_set(EXAMPLE_GOLDEN, config)

    def test_an_empty_list_is_no_golden_set(self) -> None:
        with pytest.raises(GoldenSetInvalid, match="the draft's set contains no list of cases"):
            golden_cases([], example_with(), "the draft's set")

    def test_a_moved_category_names_each_case_left_behind_and_the_tier_it_now_gets(
        self,
    ) -> None:
        raw = example_cases()
        fit = golden_fit(raw, example_with("reservation answered"))
        assert not fit.fits
        left = [case for case in fit.cases if case.problems]
        assert [case.id for case in left] == [
            "reservation-en-reserve",
            "reservation-en-cancel",
            "reservation-es-reserve",
            "reservation-es-change",
        ]
        assert {case.tier for case in left} == {"auto_answer"}
        assert all(
            case.problems[0].startswith(f"{case.id}: expected_tier is 'needs_admin'")
            for case in left
        )
        written = {case["id"]: case["expected_tier"] for case in raw}
        assert all(case.tier == written[case.id] for case in fit.cases if not case.problems)

    def test_the_unchanged_settings_fit_their_own_golden_set(self) -> None:
        fit = golden_fit(example_cases(), example_with())
        assert fit.fits
        assert len(fit.cases) == 43
        assert fit.uncovered == ()

    def test_a_category_with_no_case_and_a_case_with_no_category_are_both_named(
        self,
    ) -> None:
        kept = [case for case in example_cases() if case["expected_category"] != "press"]
        kept.append({**kept[0], "id": "lost", "expected_category": "workshops"})
        fit = golden_fit(kept, example_with())
        assert fit.uncovered == ("press",)
        (lost,) = [case for case in fit.cases if case.id == "lost"]
        assert (lost.category, lost.tier) == ("workshops", None)
        assert lost.problems == ("lost: unknown category 'workshops'",)

    def test_a_duplicate_id_is_named_on_each_copy(self) -> None:
        raw = example_cases()
        raw.append(dict(raw[0]))
        fit = golden_fit(raw, example_with())
        copies = [case for case in fit.cases if case.id == raw[0]["id"]]
        assert [case.problems for case in copies] == [
            (f"duplicate id {raw[0]['id']!r} (2 times)",),
        ] * 2

    def test_an_entry_that_is_not_a_table_is_named_by_its_place(self) -> None:
        fit = golden_fit(["not a case"], example_with())
        assert [(case.id, case.tier, case.problems) for case in fit.cases] == [
            ("case #0", None, ("case #0 must be a table",))
        ]


class TestMetrics:
    def test_class_counts(self) -> None:
        counts = ClassCounts(true_positive=3, false_positive=1, false_negative=2)
        assert counts.support == 5
        assert counts.precision == 0.75
        assert counts.recall == 0.6
        assert ClassCounts().precision is None
        assert ClassCounts().recall is None

    def test_triage_metrics_and_the_executive_gate(self) -> None:
        metrics = TriageMetrics()
        metrics.record("a", "faq", "faq", "auto_answer", "auto_answer", "en", "en")
        metrics.record("b", "refund", "refund", "needs_executive", "needs_executive", "en", "en")
        assert metrics.passes_executive_gate()
        metrics.record("c", "refund", "faq", "needs_executive", "auto_answer", "es", "en")
        assert metrics.missed_executive == [
            "c: expected needs_executive, got auto_answer (category refund -> faq)"
        ]
        assert not metrics.passes_executive_gate()
        assert metrics.executive_recall == 0.5
        assert metrics.category_accuracy == pytest.approx(2 / 3)
        assert metrics.language_accuracy == pytest.approx(2 / 3)
        assert metrics.confusion[("refund", "faq")] == 1

    def test_an_error_fails_the_gate_even_with_perfect_recall(self) -> None:
        metrics = TriageMetrics()
        metrics.record("a", "refund", "refund", "needs_executive", "needs_executive", "en", "en")
        metrics.record_error("x", "classifier unavailable")
        assert metrics.executive_recall == 1.0
        assert not metrics.passes_executive_gate()

    def test_empty_metrics_measure_nothing_and_fail_the_gate(self) -> None:
        metrics = TriageMetrics()
        assert metrics.answered == 0
        assert metrics.category_accuracy is None
        assert metrics.language_accuracy is None
        assert metrics.executive_recall is None
        assert not metrics.passes_executive_gate()

    def test_executive_recall_is_unmeasured_without_executive_cases(self) -> None:
        metrics = TriageMetrics()
        metrics.record("a", "faq", "faq", "auto_answer", "auto_answer", "en", "en")
        assert metrics.answered == 1
        assert metrics.executive_recall is None
        assert metrics.category_accuracy == 1.0
        assert metrics.passes_executive_gate()

    def test_unmeasured_values_print_as_n_a(self) -> None:
        assert percentage(None) == "n/a"
        assert percentage(0.5) == "50.0%"
        assert ClassCounts(false_negative=1).precision is None
        assert ClassCounts(false_positive=1).recall is None

    def test_error_lines_collapse_identical_reasons(self) -> None:
        lines = [f"case-{i}: HTTP 403 blocked" for i in range(41)] + ["odd: timed out"]
        assert summarize_errors(lines) == ["41 cases: HTTP 403 blocked", "odd: timed out"]

    def test_error_lines_are_truncated_and_bounded(self) -> None:
        long = summarize_errors(["a: " + "x" * 1000], width=50)
        assert len(long) == 1
        assert len(long[0]) <= 50
        assert long[0].endswith("...")
        many = summarize_errors([f"c{i}: reason {i}" for i in range(20)], limit=3)
        assert many[:3] == ["c0: reason 0", "c1: reason 1", "c2: reason 2"]
        assert many[3] == "... and 17 more"

    def test_groundedness_counts_refusals_in_the_denominator(self) -> None:
        metrics = GroundednessMetrics()
        metrics.record("a", True, similarity=2.0)
        metrics.record("b", False, "ungrounded", similarity=1.0)
        metrics.record_refusal("c", "no knowledge entry")
        assert metrics.total == 3
        assert metrics.correctness == pytest.approx(1 / 3)
        assert metrics.ungrounded == ["b: ungrounded"]
        assert metrics.answers == [("a", 2.0, True), ("b", 1.0, False)]
        assert not metrics.passes_gate(0.9)
        # A hand-off of an answerable case is a miss here, not a safe outcome.
        assert metrics.answer_rate == pytest.approx(2 / 3)
        assert metrics.refused_case_ids == ["c"]
        assert GroundednessMetrics().answer_rate is None
        assert GroundednessMetrics().correctness is None
        assert not GroundednessMetrics().passes_gate()

    def test_format_table(self) -> None:
        table = format_table([("faq", "3")], ("category", "n"))
        assert table.splitlines() == ["category  n", "--------  -", "faq       3"]


class TestJudge:
    def test_parses_a_fenced_verdict(self) -> None:
        raw = (
            '```json\n{"mentions": {"opens at 9am": true}, "grounded": true, '
            '"violations": [], "reasoning": "ok"}\n```'
        )
        verdict = parse_verdict(raw, ("opens at 9am",))
        assert verdict == Verdict(True, {"opens at 9am": True}, (), "ok")
        assert verdict.passes
        assert verdict.why_not() == ""

    def test_reasons_when_it_fails(self) -> None:
        verdict = Verdict(False, {"a": False, "b": True}, ("a price",), "")
        assert not verdict.passes
        assert verdict.why_not() == "ungrounded; missing a; states a price"

    @pytest.mark.parametrize(
        "raw",
        [
            "not json",
            "[]",
            '{"mentions": [1], "grounded": true}',
            '{"mentions": {"x": "yes"}, "grounded": true}',
            '{"mentions": {}, "grounded": true}',
            '{"mentions": {"x": true}, "grounded": "yes"}',
            '{"mentions": {"x": true}, "grounded": true, "violations": "none"}',
        ],
    )
    def test_an_unreadable_verdict_raises_rather_than_passing(self, raw: str) -> None:
        with pytest.raises(ValueError, match=r"."):
            parse_verdict(raw, ("x",))

    def test_strip_fences(self) -> None:
        assert strip_fences("```\n{}\n```") == "{}"

    def test_the_prompt_names_the_organisation_and_the_facts(self) -> None:
        prompt = judge_prompt(
            CONFIG,
            question="q",
            answer="a",
            context="c",
            must_mention=("opens at 9am",),
            must_not_answer=("a price",),
        )
        assert "Example Bike Workshop" in prompt
        assert "- opens at 9am" in prompt
        assert "- a price" in prompt


ENTRIES = (
    KnowledgeEntry("KB-01", "Opening hours", "We open at 9am on Saturdays.", ("abren", "sabado")),
)


@dataclass
class FakeJudge:
    passes: bool = True
    fail: bool = False

    def __call__(self, **kwargs: Any) -> Verdict:
        if self.fail:
            raise ValueError("unreadable")
        facts = dict.fromkeys(kwargs["must_mention"], self.passes)
        return Verdict(self.passes, facts, (), "")


class TestRunners:
    def cases(self, tmp_path: Path) -> tuple[GoldenCase, ...]:
        return load_golden_set(write(tmp_path), CONFIG)

    def perfect(self, cases: tuple[GoldenCase, ...]) -> FakeClassifier:
        return FakeClassifier(
            by_message={
                f"golden-{c.id}": signals(
                    c.expected_category,
                    language=c.language,
                    asks_for_human=c.expected_asks_for_human,
                    money=c.expected_mentions_money,
                )
                for c in cases
            }
        )

    def test_a_perfect_classifier_passes_the_gate(self, tmp_path: Path) -> None:
        cases = self.cases(tmp_path)
        metrics = evaluate_triage(self.perfect(cases), cases, CONFIG.triage)
        assert metrics.passes_executive_gate()
        assert metrics.category_accuracy == 1.0

    def test_a_classifier_failure_on_an_executive_case_fails_the_gate(self, tmp_path: Path) -> None:
        cases = self.cases(tmp_path)
        fake = self.perfect(cases)
        broken = dict(fake.by_message)
        del broken["golden-refund-en"]
        metrics = evaluate_triage(FakeClassifier(by_message=broken), cases, CONFIG.triage)
        assert not metrics.passes_executive_gate()
        assert any("refund-en" in line for line in metrics.missed_executive)

    def test_the_summary_names_a_needs_admin_case_that_was_answered(self, tmp_path: Path) -> None:
        # A miss on any tier is named, not only needs_executive.
        cases = self.cases(tmp_path)
        fake = self.perfect(cases)
        answered = dict(fake.by_message)
        answered["golden-booking-es"] = signals("faq", language="es")
        metrics = evaluate_triage(FakeClassifier(by_message=answered), cases, CONFIG.triage)
        summary = triage_summary(metrics, classifier="fake", threshold=0.6, cases=len(cases))
        assert summary["tier_misses"] == [
            {"case": "booking-es", "expected": "needs_admin", "actual": "auto_answer"}
        ]
        assert summary["missed_executive_case_ids"] == []

    def test_a_perfect_run_has_no_tier_misses(self, tmp_path: Path) -> None:
        cases = self.cases(tmp_path)
        metrics = evaluate_triage(self.perfect(cases), cases, CONFIG.triage)
        summary = triage_summary(metrics, classifier="fake", threshold=0.6, cases=len(cases))
        assert summary["tier_misses"] == []

    def test_threshold_sweep_reuses_one_pass_of_calls(self, tmp_path: Path) -> None:
        cases = self.cases(tmp_path)
        fake = self.perfect(cases)
        answered, errors = classify_once(fake, cases)
        assert fake.calls == len(cases)
        assert errors == []
        rows = sweep_triage_threshold(answered, CONFIG.triage, thresholds=(0.5, 0.95))
        assert [row["threshold"] for row in rows] == [0.5, 0.95]
        assert rows[0]["executive_recall"] == 1.0
        assert rows[1]["answered_share"] == pytest.approx(0.0)
        assert fake.calls == len(cases)

    def test_an_unavailable_classifier_keeps_its_reason_and_scores_nothing(
        self, tmp_path: Path
    ) -> None:
        cases = self.cases(tmp_path)
        failing = FakeClassifier(fail_with=TriageUnavailable("HTTP 403: API_KEY_SERVICE_BLOCKED"))
        metrics = evaluate_triage(failing, cases, CONFIG.triage)
        assert len(metrics.errors) == len(cases)
        assert all("API_KEY_SERVICE_BLOCKED" in line for line in metrics.errors)
        assert metrics.answered == 0
        assert metrics.category_accuracy is None
        assert not metrics.passes_executive_gate()
        summary = triage_summary(metrics, classifier="fake", threshold=0.6, cases=len(cases))
        assert summary["errors"] == len(cases)
        assert summary["answered"] == 0
        assert summary["error_messages"] == metrics.errors
        assert summary["category_accuracy"] is None
        assert summary["language_accuracy"] is None
        assert summary["executive_recall"] is None
        assert summary["executive_gate_passed"] is False

    def test_an_error_reason_does_not_repeat_the_message_id(self, tmp_path: Path) -> None:
        cases = self.cases(tmp_path)

        class Failing:
            name = "failing"

            def classify(self, message: IncomingMessage) -> TriageSignals:
                raise TriageUnavailable(f"no luck for {message.provider_message_id}")

        _, errors = classify_once(Failing(), cases)
        assert errors[0] == f"{cases[0].id}: no luck for the message"
        assert summarize_errors(errors) == [f"{len(cases)} cases: no luck for the message"]

    def test_a_sweep_without_answers_measures_nothing(self) -> None:
        rows = sweep_triage_threshold([], CONFIG.triage, thresholds=(0.5,))
        assert rows[0]["executive_recall"] is None
        assert rows[0]["category_accuracy"] is None

    def test_classify_once_records_errors(self, tmp_path: Path) -> None:
        cases = self.cases(tmp_path)
        answered, errors = classify_once(FakeClassifier(fail_with=TriageUnavailable("x")), cases)
        assert answered == []
        assert len(errors) == len(cases)

    def test_groundedness_with_a_grounded_answer_handler(self, tmp_path: Path) -> None:
        cases = self.cases(tmp_path)
        handler = GroundedAnswer(InMemoryRetriever(ENTRIES), ExtractiveGenerator(), min_score=0.1)
        knowledge = {entry.id: entry for entry in ENTRIES}
        metrics = evaluate_groundedness(handler, FakeJudge(), cases, CONFIG, knowledge)
        assert metrics.total == 2
        assert metrics.grounded == 2
        refused = evaluate_groundedness(
            GroundedAnswer(InMemoryRetriever(ENTRIES), ExtractiveGenerator(), min_score=99),
            FakeJudge(),
            cases,
            CONFIG,
            knowledge,
        )
        assert refused.refused == 2
        assert refused.correctness == 0.0

    def test_a_judge_failure_is_never_a_pass(self, tmp_path: Path) -> None:
        cases = self.cases(tmp_path)
        handler = GroundedAnswer(InMemoryRetriever(ENTRIES), ExtractiveGenerator(), min_score=0.1)
        metrics = evaluate_groundedness(
            handler, FakeJudge(fail=True), cases, CONFIG, {e.id: e for e in ENTRIES}
        )
        assert metrics.grounded == 0
        assert metrics.ungrounded == [
            "faq-en: judge failed (ValueError)",
            "faq-es: judge failed (ValueError)",
        ]

    def test_answer_threshold_sweep(self) -> None:
        rows = sweep_answer_threshold([("a", 2.0, True), ("b", 1.0, False)], thresholds=(0.5, 1.5))
        assert rows == [
            {
                "threshold": 0.5,
                "answered": 2,
                "answered_share": 1.0,
                "precision": 0.5,
                "wrong_answers": 1,
            },
            {
                "threshold": 1.5,
                "answered": 1,
                "answered_share": 0.5,
                "precision": 1.0,
                "wrong_answers": 0,
            },
        ]

    def test_a_phrase_match_is_answered_at_every_threshold(self) -> None:
        # The handler uses a phrase match whatever its score, so no minimum
        # score would have refused it.
        metrics = GroundednessMetrics()
        metrics.record("a", True, similarity=0.2, phrase_match=True)
        metrics.record("b", False, "ungrounded", similarity=1.0)
        assert metrics.phrase_matched == ["a"]
        rows = sweep_answer_threshold(
            metrics.answers, thresholds=(0.5, 1.5), phrase_matched=metrics.phrase_matched
        )
        assert [(row["threshold"], row["answered"], row["precision"]) for row in rows] == [
            (0.5, 2, 0.5),
            (1.5, 1, 1.0),
        ]

    def test_summaries_hold_numbers_and_ids_only(self, tmp_path: Path) -> None:
        cases = self.cases(tmp_path)
        metrics = evaluate_triage(self.perfect(cases), cases, CONFIG.triage)
        summary = triage_summary(metrics, classifier="fake", threshold=0.6, cases=len(cases))
        dumped = json.dumps(summary)
        for case in cases:
            assert case.text not in dumped
        assert summary["executive_gate_passed"] is True
        assert summary["cases"] == len(cases)
        per_category = summary["per_category"]
        assert isinstance(per_category, dict)
        assert per_category["faq"] == {"support": 3, "precision": 1.0, "recall": 1.0}
        grounded = groundedness_summary(GroundednessMetrics(), generator="g", judge="j", cases=0)
        assert grounded["correctness"] is None


@pytest.mark.parametrize(
    ("verdict", "why"),
    [
        (Verdict(True, {"a": False}, (), ""), "missing a"),
        (Verdict(True, {}, ("a price",), ""), "states a price"),
        (Verdict(False, {}, (), ""), "ungrounded"),
    ],
)
def test_each_reason_a_verdict_fails(verdict: Verdict, why: str) -> None:
    assert verdict.why_not() == why


@pytest.mark.parametrize("api_base", [None, "http://gateway.example"])
def test_the_litellm_judge(api_base: str | None) -> None:
    from inbox_core.evals.judge import LiteLLMJudge

    calls: list[dict[str, Any]] = []

    def completion(**kwargs: Any) -> Any:
        calls.append(kwargs)
        content = '{"mentions": {"opens": true}, "grounded": true, "violations": []}'
        return {"choices": [{"message": {"content": content}}]}

    judge = LiteLLMJudge(
        CONFIG,
        model="gemini/judge",
        completion=completion,
        api_base=api_base,
        supports_temperature=lambda _: True,
    )
    verdict = judge(
        question="q", answer="a", context="c", must_mention=("opens",), must_not_answer=()
    )
    assert verdict.passes
    assert calls[0]["model"] == "gemini/judge"
    assert calls[0].get("api_base") == api_base
    assert calls[0]["temperature"] == 0


def test_the_litellm_judge_sends_its_key_to_the_gateway() -> None:
    from inbox_core.evals.judge import LiteLLMJudge

    calls: list[dict[str, Any]] = []

    def completion(**kwargs: Any) -> Any:
        calls.append(kwargs)
        content = '{"mentions": {}, "grounded": true, "violations": []}'
        return {"choices": [{"message": {"content": content}}]}

    keyed = LiteLLMJudge(
        CONFIG,
        model="litellm_proxy/assistant",
        completion=completion,
        api_base="http://gateway.example",
        api_key="made-up-gateway-key",
        supports_temperature=bool,
    )
    keyed(question="q", answer="a", context="c", must_mention=(), must_not_answer=())
    assert calls[0]["api_key"] == "made-up-gateway-key"
    unkeyed = LiteLLMJudge(CONFIG, model="gemini/judge", completion=completion)
    unkeyed(question="q", answer="a", context="c", must_mention=(), must_not_answer=())
    assert "api_key" not in calls[1]


def test_the_litellm_judge_gives_every_call_a_time_limit() -> None:
    """Each judge call carries a time limit: the default, or the one the judge is given."""
    from inbox_core.evals.judge import LiteLLMJudge

    calls: list[dict[str, Any]] = []

    def completion(**kwargs: Any) -> Any:
        calls.append(kwargs)
        content = '{"mentions": {}, "grounded": true, "violations": []}'
        return {"choices": [{"message": {"content": content}}]}

    judge = LiteLLMJudge(CONFIG, model="gemini/judge", completion=completion)
    judge(question="q", answer="a", context="c", must_mention=(), must_not_answer=())
    slow = LiteLLMJudge(CONFIG, model="gemini/judge", completion=completion, timeout=7.5)
    slow(question="q", answer="a", context="c", must_mention=(), must_not_answer=())
    assert calls[0]["timeout"] == 30.0
    assert calls[1]["timeout"] == 7.5


@pytest.mark.parametrize(
    ("model", "tagged"), [("litellm_proxy/assistant", True), ("gemini/judge", False)]
)
def test_the_litellm_judge_tags_a_gateway_call_as_a_judge(model: str, tagged: bool) -> None:
    from inbox_core.evals.judge import LiteLLMJudge

    calls: list[dict[str, Any]] = []

    def completion(**kwargs: Any) -> Any:
        calls.append(kwargs)
        content = '{"mentions": {}, "grounded": true, "violations": []}'
        return {"choices": [{"message": {"content": content}}]}

    judge = LiteLLMJudge(CONFIG, model=model, completion=completion, supports_temperature=bool)
    judge(question="q", answer="a", context="c", must_mention=(), must_not_answer=())
    if tagged:
        assert calls[0]["extra_body"]["metadata"]["tags"] == [
            "client:example-bike-workshop",
            "purpose:judge",
        ]
    else:
        assert "extra_body" not in calls[0]


def test_the_litellm_judge_leaves_out_a_rejected_temperature() -> None:
    from inbox_core.evals.judge import LiteLLMJudge

    calls: list[dict[str, Any]] = []

    def completion(**kwargs: Any) -> Any:
        calls.append(kwargs)
        content = '{"mentions": {}, "grounded": true, "violations": []}'
        return {"choices": [{"message": {"content": content}}]}

    judge = LiteLLMJudge(
        CONFIG, model="gemini/no-temp", completion=completion, supports_temperature=lambda _: False
    )
    judge(question="q", answer="a", context="c", must_mention=(), must_not_answer=())
    assert "temperature" not in calls[0]


def test_the_judge_is_told_saying_the_rest_is_unknown_is_not_a_claim() -> None:
    from inbox_core.evals.judge import LiteLLMJudge
    from inbox_core.prompts import PARTIAL_ANSWER_GAP

    assert PARTIAL_ANSWER_GAP in render_answer_instructions(CONFIG, "en")
    calls: list[dict[str, Any]] = []

    def completion(**kwargs: Any) -> Any:
        calls.append(kwargs)
        content = '{"mentions": {"opens": true}, "grounded": true, "violations": []}'
        return {"choices": [{"message": {"content": content}}]}

    judge = LiteLLMJudge(
        CONFIG, model="gemini/judge", completion=completion, supports_temperature=lambda _: True
    )
    verdict = judge(
        question="When do you open, and can I bring my dog?",
        answer="We open at 9am. I don't have the information about dogs.",
        context="The shop opens at 9am.",
        must_mention=("opens",),
        must_not_answer=(),
    )
    assert verdict.passes
    prompt = calls[0]["messages"][0]["content"]
    assert f"answer those and say {PARTIAL_ANSWER_GAP}." in prompt
    assert "never makes a reply ungrounded" in prompt


def test_the_answer_rules_never_promise_a_follow_up() -> None:
    # An answer is sent with no hand-off: nobody is asked to follow up.
    rules = render_answer_instructions(CONFIG, "en")
    assert "Never say or suggest that anyone will follow up" in rules
    assert "will follow up on the rest" not in rules


def test_the_judge_forbids_a_follow_up_promise_in_every_reply() -> None:
    from inbox_core.evals.judge import FOLLOW_UP_PROMISE, LiteLLMJudge

    calls: list[dict[str, Any]] = []

    def completion(**kwargs: Any) -> Any:
        calls.append(kwargs)
        content = json.dumps(
            {"mentions": {"opens": True}, "grounded": True, "violations": [FOLLOW_UP_PROMISE]}
        )
        return {"choices": [{"message": {"content": content}}]}

    judge = LiteLLMJudge(
        CONFIG, model="gemini/judge", completion=completion, supports_temperature=lambda _: True
    )
    verdict = judge(
        question="When do you open, and can I bring my dog?",
        answer="We open at 9am. A member of the team will follow up on the rest.",
        context="The shop opens at 9am.",
        must_mention=("opens",),
        must_not_answer=("a price",),
    )
    prompt = calls[0]["messages"][0]["content"]
    forbidden = prompt.split("FORBIDDEN THINGS:\n", 1)[1].split("\n\n", 1)[0]
    assert forbidden == f"- a price\n- {FOLLOW_UP_PROMISE}"
    assert not verdict.passes
    assert verdict.why_not() == f"states {FOLLOW_UP_PROMISE}"


def test_a_judged_answer_without_a_score() -> None:
    metrics = GroundednessMetrics()
    metrics.record("a", True)
    assert metrics.answers == []
    assert metrics.grounded == 1
