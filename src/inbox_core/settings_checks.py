"""The checks a draft of a client's settings passes before it can be published.

The code checks and the client's known questions run for every change and a
failure refuses the publish. The client's golden set grows with the risk: a
draft that lets the assistant answer more on its own (:func:`widened_by`) is
published only once a golden-set run of that draft passes
(:meth:`inbox_core.chatwoot.live.LiveSettings.save` holds it until then), and
for any other draft it is an optional test an administrator may run first.

**The code checks** build the whole draft: it must be a mapping
:meth:`inbox_core.config.ClientConfig.from_mapping` accepts, hold no secret
(:func:`inbox_core.settings_versions.secret_problems`), and build into a
classifier, handlers, notifications and a history reader that fit it.

**The known questions** are the client's ``smoke_checks``. Each is asked of a
throwaway pipeline built from the draft, as a trial: nothing is sent or stored,
and each reply must contain every phrase the check names.

**The golden set** is the draft's own golden cases, kept with its settings in
the same version (:mod:`inbox_core.settings_versions`), so a draft that moves a
category carries the cases changed with it. It is scored with the evaluation
runners against the draft: the classifier must reach 100 percent recall on
``needs_executive`` with no case left unclassified, and at least
:data:`GROUNDEDNESS_GATE` of the answerable cases must be answered and judged
grounded. Every check report says how each case fits the draft
(:func:`inbox_core.evals.golden.golden_fit`), which calls no model.

A check's detail names counts, case ids and setting names. It never quotes a
visitor's message or a model's reply.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal, Protocol, cast

from inbox_core.config import ClientConfig, ConfigError, DeliveryPolicy, TriagePolicy
from inbox_core.delivery import DeliveryMode
from inbox_core.evals.golden import GoldenFit, GoldenSetInvalid, golden_cases, golden_fit
from inbox_core.evals.judge import Judge
from inbox_core.evals.metrics import percentage
from inbox_core.evals.runners import (
    GroundednessCase,
    evaluate_groundedness,
    evaluate_triage,
)
from inbox_core.handlers import Handler
from inbox_core.knowledge import KnowledgeEntry, fold
from inbox_core.knowledge.replies import reply_problems
from inbox_core.settings_versions import (
    SettingsRejected,
    normalise_golden,
    normalise_mapping,
    secret_problems,
)
from inbox_core.triage import TriageClassifier, decide
from inbox_core.trial import Trial

__all__ = [
    "GROUNDEDNESS_GATE",
    "CheckReport",
    "CheckResult",
    "DraftBuilder",
    "DraftRuntime",
    "check_code",
    "check_draft",
    "check_golden",
    "known_question_problems",
    "widened_by",
]

GROUNDEDNESS_GATE = 0.9
"""The share of answerable golden cases that must be answered and judged grounded."""

CheckStatus = Literal["passed", "failed", "skipped"]


@dataclass(frozen=True)
class CheckResult:
    """One check's result: ``detail`` is a plain sentence, ``problems`` what to fix."""

    name: str
    status: CheckStatus
    detail: str
    problems: tuple[str, ...] = ()
    cases: tuple[Mapping[str, Any], ...] = ()
    """For a golden-set run: what each sorting test got, by case id, never a message or a reply."""
    answer_checks: tuple[Mapping[str, Any], ...] = ()
    """For a golden-set run: how each known question was answered, by its number."""


@dataclass(frozen=True)
class CheckReport:
    """Every check run on a draft, why the golden set must pass first, and how its cases fit.

    ``golden_fit`` is None when the code checks failed.
    """

    results: tuple[CheckResult, ...]
    widened: tuple[str, ...] = ()
    golden_required: bool = False
    golden_fit: GoldenFit | None = None

    @property
    def passed(self) -> bool:
        """Whether no check failed."""
        return all(result.status != "failed" for result in self.results)

    def as_data(self) -> dict[str, Any]:
        """The report as plain data for the console."""
        data: dict[str, Any] = {
            "passed": self.passed,
            "widened": list(self.widened),
            "golden_required": self.golden_required,
            "checks": [
                {
                    "name": result.name,
                    "status": result.status,
                    "detail": result.detail,
                    "problems": list(result.problems),
                }
                for result in self.results
            ],
        }
        if self.golden_fit is not None:
            data["golden_fit"] = {
                "fits": self.golden_fit.fits,
                "cases": [
                    {
                        "id": case.id,
                        "category": case.category,
                        "tier": case.tier,
                        "problems": list(case.problems),
                    }
                    for case in self.golden_fit.cases
                ],
                "uncovered": list(self.golden_fit.uncovered),
            }
        return data


class DraftBuilder(Protocol):
    """What the code checks need: to build a draft's parts and throw them away."""

    def dry_build(self, config: ClientConfig) -> None:
        """Build every part the draft needs, as a publish would, and raise if one fails."""


class DraftRuntime(DraftBuilder, Protocol):
    """What the checks need to try a draft without touching what is live."""

    def trial(self, config: ClientConfig, text: str) -> Trial:
        """Run ``text`` as a dry run through a throwaway pipeline built from ``config``."""

    def classifier(self, config: ClientConfig) -> TriageClassifier:
        """The classifier for the golden set's triage run."""

    def handler(self, config: ClientConfig) -> Handler:
        """The handler that answers an answerable case."""

    def judge(self, config: ClientConfig) -> Judge | None:
        """The groundedness judge, or None when this service has none."""

    def knowledge(self) -> Mapping[str, KnowledgeEntry]:
        """The knowledge entries by id, for the judge."""


_RANK = {DeliveryMode.OFF: 0, DeliveryMode.DRAFT: 1, DeliveryMode.AUTO: 2}


def _threshold_lowered(old: TriagePolicy, new: TriagePolicy) -> bool:
    return (
        old.confidence_threshold is not None
        and new.confidence_threshold is not None
        and new.confidence_threshold < old.confidence_threshold
    )


def _effective(policy: DeliveryPolicy, channel: str, inbox: str) -> DeliveryMode:
    """The mode a message on ``channel`` in ``inbox`` gets: inbox, then channel, then ``mode``."""
    if inbox in policy.inboxes:
        return policy.inboxes[inbox]
    return policy.channels.get(channel, policy.mode)


def _mode_raised(old: DeliveryPolicy, new: DeliveryPolicy) -> list[str]:
    """Where a message now sends more than before, judged on what it actually gets.

    Comparing every channel against every inbox, plus a message with neither,
    catches a raised ``mode``, a raised override, and an override removed so
    that the (higher) general mode applies.
    """
    channels = {"", *old.channels, *new.channels}
    inboxes = {"", *old.inboxes, *new.inboxes}
    reasons = []
    if _RANK[new.mode] > _RANK[old.mode]:
        reasons.append("delivery.mode sends more on its own")
    for inbox in sorted(inboxes - {""}):
        if any(
            _RANK[_effective(new, channel, inbox)] > _RANK[_effective(old, channel, inbox)]
            for channel in channels
        ):
            reasons.append(f"delivery.inboxes.{inbox} sends more on its own")
    for channel in sorted(channels - {""}):
        if _RANK[_effective(new, channel, "")] > _RANK[_effective(old, channel, "")]:
            reasons.append(f"delivery.channels.{channel} sends more on its own")
    return reasons


_PRICE_RANK = {"always_hand_off": 0, "published_prices_only": 1}
_SERVICE_MIN_SCORE = 2.0
"""What the service uses when ``knowledge.min_score`` is unset (see ``KnowledgePolicy``)."""


def _knowledge_widened(old: ClientConfig, new: ClientConfig) -> list[str]:
    reasons = []
    if new.knowledge.answering == "whole" and old.knowledge.answering != "whole":
        reasons.append("knowledge.answering")
    before = _SERVICE_MIN_SCORE if old.knowledge.min_score is None else old.knowledge.min_score
    after = _SERVICE_MIN_SCORE if new.knowledge.min_score is None else new.knowledge.min_score
    if after < before:
        reasons.append("knowledge.min_score")
    return reasons


def widened_by(old: ClientConfig | None, new: ClientConfig) -> tuple[str, ...]:
    """How ``new`` lets the assistant answer more on its own than ``old``, as setting names.

    A change widens when more messages can be answered without a person, or
    when what is answered goes out with less review: a category that may be
    answered (including the catch-all topic), a lower confidence threshold, a
    looser price rule, a new published-money topic, a lower knowledge
    ``min_score``, whole-knowledge answering, a mode that sends instead of
    drafting (including by removing an override), a language no longer handed
    to a person, or a higher cap. With
    no earlier settings, nothing is widened.
    """
    if old is None:
        return ()
    reasons: list[str] = []
    for name in sorted(new.triage.auto_answer_categories - old.triage.auto_answer_categories):
        reasons.append(f"triage.categories[{name}].auto_answer")
    if _threshold_lowered(old.triage, new.triage):
        reasons.append("triage.confidence_threshold")
    if _PRICE_RANK[new.triage.prices] > _PRICE_RANK[old.triage.prices]:
        reasons.append("triage.prices")
    if set(new.triage.published_money_topics) - set(old.triage.published_money_topics):
        reasons.append("triage.published_money_topics")
    reasons.extend(_knowledge_widened(old, new))
    answered_before = {code for code in old.triage.languages if old.triage.answers_language(code)}
    for language in sorted(c for c in new.triage.languages if new.triage.answers_language(c)):
        if language not in answered_before:
            # A language that was already supported was handed back from a person; any other
            # was added, and a new language answers from the start.
            field = "person_languages" if language in old.triage.languages else "languages"
            reasons.append(f"triage.{field}[{language}]")
    reasons.extend(_mode_raised(old.delivery, new.delivery))
    if new.delivery.daily_send_cap > old.delivery.daily_send_cap:
        reasons.append("delivery.daily_send_cap")
    if new.delivery.per_sender_daily_cap > old.delivery.per_sender_daily_cap:
        reasons.append("delivery.per_sender_daily_cap")
    if (
        new.delivery.max_bot_replies_per_conversation
        > old.delivery.max_bot_replies_per_conversation
    ):
        reasons.append("delivery.max_bot_replies_per_conversation")
    return tuple(reasons)


def check_code(
    mapping: Mapping[str, Any],
    runtime: DraftBuilder,
    golden: Sequence[Mapping[str, Any]] = (),
) -> tuple[ClientConfig | None, CheckResult]:
    """The code checks: the draft and its golden cases save, hold no secret, and it builds."""
    try:
        clean = normalise_mapping(mapping)
    except SettingsRejected as exc:
        return None, CheckResult("code", "failed", "The settings cannot be saved.", exc.problems)
    try:
        normalise_golden(golden)
    except SettingsRejected as exc:
        return None, CheckResult(
            "code", "failed", "The golden cases cannot be saved.", exc.problems
        )
    secrets = secret_problems(clean)
    if secrets:
        return None, CheckResult(
            "code",
            "failed",
            "The settings hold something that looks like a secret.",
            tuple(secrets),
        )
    try:
        config = ClientConfig.from_mapping(clean, "the draft")
    except ConfigError as exc:
        return None, CheckResult(
            "code", "failed", "The settings are not a valid client configuration.", exc.problems
        )
    try:
        runtime.dry_build(config)
    except ConfigError as exc:
        return None, CheckResult("code", "failed", "The settings do not build.", exc.problems)
    except Exception as exc:
        # Only the type: a provider's message can echo what it was given.
        return None, CheckResult(
            "code",
            "failed",
            "The settings do not build.",
            (f"build failed ({type(exc).__name__})",),
        )
    return config, CheckResult("code", "passed", "The whole draft validates and builds.")


class _TrialOnly:
    """The one thing the known questions need of a runtime: to try a message."""

    def __init__(self, trial: Callable[[ClientConfig, str], Trial]) -> None:
        self.trial = trial


def known_question_problems(
    config: ClientConfig, trial: Callable[[ClientConfig, str], Trial]
) -> tuple[str, ...]:
    """What the client's known questions find wrong when ``trial`` answers them; empty when fine.

    Used by changes that are not a settings draft, such as an approved answer: each problem names
    a question's number and what was missing, never a question or a reply.
    """
    return _known_questions(config, cast("DraftRuntime", _TrialOnly(trial))).problems


def _ask_known_questions(
    config: ClientConfig, runtime: DraftRuntime
) -> list[tuple[Literal["passed", "failed", "skipped"], str]]:
    """Each known question's outcome and, when it failed, what was wrong; never a reply."""
    found: list[tuple[Literal["passed", "failed", "skipped"], str]] = []
    for number, question in enumerate(config.smoke_checks, start=1):
        try:
            trial = runtime.trial(config, question.question)
        except Exception as exc:
            found.append(("failed", f"question {number} could not be tried ({type(exc).__name__})"))
            continue
        if trial.reason == "delivery is off":
            found.append(("skipped", ""))
            continue
        if trial.outcome not in ("would_send", "would_hold"):
            found.append(
                (
                    "failed",
                    f"question {number} would go to a person ({trial.reason or 'no reason'})",
                )
            )
            continue
        reply = fold(trial.reply)
        missing = sum(1 for phrase in question.answer_contains if fold(phrase) not in reply)
        if missing:
            found.append(
                ("failed", f"question {number} is answered without {missing} of its phrases")
            )
            continue
        found.append(("passed", ""))
    return found


def _known_questions(config: ClientConfig, runtime: DraftRuntime) -> CheckResult:
    questions = config.smoke_checks
    if not questions:
        return CheckResult("known_questions", "skipped", "The client names no known questions.")
    asked = _ask_known_questions(config, runtime)
    problems = [problem for status, problem in asked if status == "failed"]
    answers = tuple(
        {"number": number, "status": status} for number, (status, _) in enumerate(asked, start=1)
    )
    if all(status == "skipped" for status, _ in asked):
        return CheckResult(
            "known_questions",
            "skipped",
            "Delivery is off, so no known question can be answered.",
            answer_checks=answers,
        )
    if problems:
        return CheckResult(
            "known_questions",
            "failed",
            f"{len(problems)} of {len(questions)} known questions failed.",
            tuple(problems),
            answer_checks=answers,
        )
    return CheckResult(
        "known_questions",
        "passed",
        f"All {len(questions)} known questions answered.",
        answer_checks=answers,
    )


def answer_checks_of(report: CheckReport) -> tuple[Mapping[str, Any], ...]:
    """What each known question got in a check's report, for the run that follows it.

    A test run reuses these instead of asking the questions again, which would bill them twice.
    """
    for result in report.results:
        if result.name == "known_questions":
            return result.answer_checks
    return ()


def _quick_replies(config: ClientConfig, runtime: DraftRuntime, today: date) -> CheckResult:
    """The draft's quick replies against the knowledge: each button needs a current entry.

    The limits and the two levels are checked when the draft is read as a configuration
    (:class:`inbox_core.config.QuickRepliesPolicy`), so a draft over them fails the code check.
    Here a button whose entry is missing or expired fails the publish, and a missing language or
    a reply that states a fact its entry does not only warns: that button is answered by the
    model from its entry instead.
    """
    policy = config.quick_replies
    if not policy.enabled:
        return CheckResult("quick_replies", "skipped", "The draft sets no quick replies.")
    entries = runtime.knowledge()
    failures: list[str] = []
    warnings: list[str] = []
    languages = tuple(config.triage.languages)
    for button in policy.buttons:
        if not button.entry:
            continue
        entry = entries.get(button.entry)
        if entry is None:
            failures.append(
                f"button {button.id!r} answers from entry {button.entry}, "
                "which is not in the knowledge"
            )
            continue
        if not entry.is_current(today):
            failures.append(
                f"button {button.id!r} answers from entry {button.entry}, which has expired"
            )
            continue
        for code in languages:
            if code not in button.words:
                warnings.append(f"button {button.id!r} has no words in {code!r}")
            warnings.extend(reply_problems(entry, code, config.knowledge))
            if entry.reply(code) is None:
                warnings.append(f"entry {button.entry} has no {code!r} reply: the model answers it")
    for code in languages:
        if policy.welcome and code not in policy.welcome:
            warnings.append(f"the welcome text has no {code!r} text")
    menus = len(policy.every_menu())
    summary = f"{len(policy.buttons)} buttons in {menus} menus."
    if failures:
        return CheckResult(
            "quick_replies",
            "failed",
            f"{len(failures)} quick reply buttons cannot be answered.",
            tuple(failures),
        )
    if warnings:
        return CheckResult(
            "quick_replies",
            "passed",
            f"{summary} {len(warnings)} warnings: " + "; ".join(warnings[:6]),
        )
    return CheckResult("quick_replies", "passed", f"{summary} Every button has a current entry.")


def check_golden(
    config: ClientConfig, runtime: DraftRuntime, golden: Sequence[Mapping[str, Any]]
) -> CheckResult:
    """Score a draft's golden cases against it, with real model calls.

    Whatever the verdict, the result carries what each case got, as topics, tiers and outcomes
    only, so the console can show it beside the test. The known questions are not asked here: the
    check that starts a run has just asked them (:func:`answer_checks_of`).
    """
    if not golden:
        return CheckResult(
            "golden_set",
            "failed",
            "The draft has no golden set to test against.",
        )
    try:
        cases = golden_cases(golden, config, "the draft's golden set")
    except GoldenSetInvalid as exc:
        return CheckResult(
            "golden_set",
            "failed",
            "The golden set does not fit the draft.",
            tuple(str(exc).splitlines()[:10]),
        )
    judge = runtime.judge(config)
    if judge is None:
        return CheckResult(
            "golden_set",
            "failed",
            "This service has no judge to score answers.",
        )
    got: dict[str, dict[str, Any]] = {case.id: {"id": case.id} for case in cases}

    def classified(case: Any, found: Any, error: str | None) -> None:
        if found is not None:
            decision = decide(found, config.triage)
            got[case.id].update(
                topic=decision.category,
                tier=decision.tier,
                matched=decision.category == case.expected_category
                and decision.tier == case.expected_tier,
            )

    def answered(outcome: GroundednessCase) -> None:
        got[outcome.case.id]["answer"] = outcome.outcome

    try:
        triage = evaluate_triage(runtime.classifier(config), cases, config.triage, classified)
        grounded = evaluate_groundedness(
            runtime.handler(config), judge, cases, config, runtime.knowledge(), answered
        )
    except Exception as exc:
        return CheckResult(
            "golden_set",
            "failed",
            f"The golden set could not be run ({type(exc).__name__}).",
        )
    results = tuple(
        {
            **row,
            "ok": bool(row.get("matched")) and row.get("answer", "passed") == "passed",
        }
        for row in got.values()
    )
    problems = []
    if not triage.passes_executive_gate():
        problems.append(
            f"executive recall {percentage(triage.executive_recall)}; the gate is 100.0% with no "
            f"case unclassified ({len(triage.errors)} errors, "
            f"{len(triage.missed_executive)} missed)"
        )
    if not grounded.passes_gate(GROUNDEDNESS_GATE):
        problems.append(
            f"groundedness {percentage(grounded.correctness)}; the gate is "
            f"{GROUNDEDNESS_GATE:.1%} with no case unscored ({len(grounded.errors)} errors)"
        )
    detail = (
        f"{len(cases)} cases: executive recall {percentage(triage.executive_recall)}, "
        f"groundedness {percentage(grounded.correctness)}."
    )
    status: CheckStatus = "failed" if problems else "passed"
    return CheckResult("golden_set", status, detail, tuple(problems), cases=results)


def _fit_sentence(fit: GoldenFit) -> str:
    """What a skipped golden set would find before calling a model, as one sentence."""
    if not fit.cases:
        return " The draft has no golden cases."
    misfits = sum(1 for case in fit.cases if case.problems)
    if fit.fits:
        return f" All {len(fit.cases)} golden cases fit the draft."
    parts = []
    if misfits:
        parts.append(f"{misfits} of {len(fit.cases)} golden cases do not fit the draft")
    if fit.uncovered:
        parts.append(f"{len(fit.uncovered)} categories have no case")
    return " " + "; ".join(parts) + "."


def check_draft(
    mapping: Mapping[str, Any],
    *,
    live: ClientConfig | None,
    runtime: DraftRuntime,
    golden: Sequence[Mapping[str, Any]] = (),
) -> tuple[ClientConfig | None, CheckReport]:
    """Run the checks a draft needs, against the settings now live.

    ``golden`` is the draft's golden cases. The code checks and the known
    questions always run, and the report says how each golden case fits the
    draft. The golden set is never run here: :func:`check_golden` runs it apart
    from this report, in the background. The report's ``golden_required`` says
    the draft widens, so a publish of it must wait for a passing run.

    Returns the draft as a :class:`~inbox_core.config.ClientConfig` (None when
    the code checks failed) and the report. Later checks do not run on a draft
    whose code checks failed.
    """
    config, code = check_code(mapping, runtime, golden)
    if config is None:
        skipped = (
            CheckResult("known_questions", "skipped", "The code checks failed."),
            CheckResult("quick_replies", "skipped", "The code checks failed."),
            CheckResult("golden_set", "skipped", "The code checks failed."),
        )
        return None, CheckReport((code, *skipped))
    widened = widened_by(live, config)
    known = _known_questions(config, runtime)
    quick = _quick_replies(config, runtime, datetime.now(config.delivery.zone).date())
    fit = golden_fit(golden, config)
    if widened:
        golden_result = CheckResult(
            "golden_set",
            "skipped",
            "This change lets the assistant answer more on its own, so it is published only "
            "once the golden-set test passes on it." + _fit_sentence(fit),
        )
    else:
        golden_result = CheckResult(
            "golden_set",
            "skipped",
            "The golden set is an optional test; it was not run." + _fit_sentence(fit),
        )
    return config, CheckReport(
        (code, known, quick, golden_result),
        widened=widened,
        golden_required=bool(widened),
        golden_fit=fit,
    )
