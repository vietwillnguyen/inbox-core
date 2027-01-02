r"""``python -m inbox_core.evals``: the on-demand runners against real models.

These spend real API calls (LiteLLM reads provider keys such as
``GEMINI_API_KEY`` from the environment), so they are never run in CI.

    python -m inbox_core.evals triage --config client.toml --golden golden.toml --out triage.json
    python -m inbox_core.evals groundedness --config client.toml --golden golden.toml \\
        --knowledge knowledge.md --out grounded.json --answers-out answers.json
    python -m inbox_core.evals calibrate --config client.toml --golden golden.toml \\
        --answers answers.json
    python -m inbox_core.evals view triage.jsonl grounded.jsonl audit.jsonl --out traces.html

Summaries written hold numbers, category names, case ids and error reasons; the
reasons never carry message text or API keys. ``triage`` and ``groundedness``
also take ``--records cases.jsonl``: one JSON line per case, with its text, the
prediction or answer, and the judge's reason (see
:mod:`inbox_core.evals.records`). A rate with nothing to measure
prints as "n/a" and is null in the JSON, never 100 percent.
``groundedness --voice voice.toml`` answers in the ``[voice]`` that file
holds instead of the client's own, so a voice can be measured before a client
uses it. ``groundedness`` also reports the answer rate, the share of answerable cases
answered rather than handed to a person, and with ``--answerable-only`` reads a
set of answerable cases alone, such as short, casual phrasings.
``--extra-body '{"provider": {"data_collection": "deny", "zdr": true}}'`` sends
that JSON object with every model call (the classifier, the answer and the
judge), as OpenRouter's provider preferences, so a run can measure the route a
deployment uses without a wrapper script. It is merged into each call's own
``extra_body``, which keeps the gateway tags.
``triage`` exits 1 when the executive recall gate fails or any case could not
be classified, ``groundedness`` when correctness is below 90 percent or the
answer rate below ``--min-answer-rate``, and ``calibrate`` when any case could
not be classified. Any command exits 2,
writing no summary, when the provider reports a billing error.

``view`` calls no model: it writes one self-contained HTML page from records
files and live audit records, with every case as a tree (see
:mod:`inbox_core.evals.trace`). The page holds what its inputs hold.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import math
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from inbox_core.adapters.litellm import (
    DEFAULT_MODEL,
    LiteLLMClassifier,
    LiteLLMEmbedder,
    LiteLLMGenerator,
    client_id,
    load_completion,
    load_embedding,
)
from inbox_core.config import load_config, load_voice
from inbox_core.evals.golden import GoldenCase, answerable_cases, load_golden_set
from inbox_core.evals.judge import LiteLLMJudge
from inbox_core.evals.metrics import format_table, percentage, summarize_errors
from inbox_core.evals.ratelimit import OutOfCredits, RateLimitRetry
from inbox_core.evals.records import (
    RecordingRetriever,
    UsageMeter,
    groundedness_record,
    run_header,
    triage_record,
    write_records,
)
from inbox_core.evals.runners import (
    GroundednessCase,
    classify_once,
    evaluate_groundedness,
    evaluate_triage,
    groundedness_summary,
    sweep_answer_threshold,
    sweep_triage_threshold,
    top3_hit_rate,
    triage_summary,
)
from inbox_core.evals.trace import load_run, pair_triage, render_page
from inbox_core.handlers import GroundedAnswer
from inbox_core.knowledge import (
    InMemoryRetriever,
    Retriever,
    WholeKnowledge,
    load_markdown_knowledge,
)
from inbox_core.knowledge.hybrid import HYBRID_LIMIT, HybridView, VectorStore
from inbox_core.triage import RetryingClassifier, TriageSignals

__all__ = ["main"]

DEFAULT_JUDGE_MODEL = "gemini/gemini-3.5-flash"

DEFAULT_MIN_SCORE = 1.0
"""The groundedness eval's minimum retrieval score when neither the flag nor the client sets one."""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m inbox_core.evals", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    def common(command: argparse.ArgumentParser) -> None:
        command.add_argument("--config", required=True, type=Path)
        command.add_argument("--golden", required=True, type=Path)
        command.add_argument("--model", default=DEFAULT_MODEL)
        command.add_argument("--api-base", default=None, help="a LiteLLM gateway URL")
        command.add_argument(
            "--extra-body",
            type=_json_object,
            default=None,
            help='a JSON object sent with every model call, such as {"provider": {"zdr": true}}',
        )
        command.add_argument("--out", type=Path, default=None, help="write a JSON summary here")
        command.add_argument("--require-every-language", action="store_true")

    def records(command: argparse.ArgumentParser) -> None:
        command.add_argument(
            "--records",
            type=Path,
            default=None,
            help="write one JSON line per case here (holds case text and answers)",
        )

    triage = commands.add_parser("triage", help="may this classifier decide?")
    common(triage)
    records(triage)
    triage.add_argument("--attempts", type=int, default=3)

    grounded = commands.add_parser("groundedness", help="are the answers grounded?")
    common(grounded)
    records(grounded)
    grounded.add_argument("--knowledge", required=True, type=Path)
    grounded.add_argument("--judge-model", default=DEFAULT_JUDGE_MODEL)
    grounded.add_argument(
        "--min-score",
        type=float,
        default=None,
        help=f"default: the client's knowledge.min_score, else {DEFAULT_MIN_SCORE}",
    )
    grounded.add_argument("--answers-out", type=Path, default=None)
    grounded.add_argument(
        "--min-answer-rate",
        type=_share,
        default=None,
        help="fail when fewer answerable cases than this share (0 to 1) are answered",
    )
    grounded.add_argument(
        "--max-answer-rate",
        type=_share,
        default=None,
        help="for a set of questions the knowledge cannot answer: fail when more than this "
        "share (0 to 1) are answered instead of handed to a person; replaces the "
        "correctness gate",
    )
    grounded.add_argument(
        "--embedding-model",
        default=None,
        help="answer by hybrid search, embedding with this LiteLLM model (a gateway route "
        "such as litellm_proxy/embedding, or a provider's); omit for keyword search alone",
    )
    grounded.add_argument(
        "--voice",
        type=Path,
        default=None,
        help="answer in the [voice] this file holds instead of the client's own",
    )
    grounded.add_argument(
        "--answerable-only",
        action="store_true",
        help="the golden set holds only auto_answer cases, such as short casual phrasings",
    )

    calibrate = commands.add_parser("calibrate", help="sweep both thresholds")
    common(calibrate)
    calibrate.add_argument("--answers", type=Path, default=None)

    view = commands.add_parser("view", help="write a trace page from records and audit files")
    view.add_argument(
        "inputs", nargs="+", type=Path, help="records files (--records) and audit JSONL or logs"
    )
    view.add_argument("--out", required=True, type=Path, help="the HTML file to write")
    view.add_argument(
        "--knowledge",
        type=Path,
        default=None,
        help="a knowledge file, to show titles for the entry ids in audit records",
    )
    return parser


def _rounded_share(value: float | None) -> float | None:
    return None if value is None else round(value, 4)


def _share(text: str) -> float:
    """A share from 0 to 1, for argparse."""
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not 0 <= value <= 1:
        raise argparse.ArgumentTypeError(f"must be a number between 0 and 1, not {text!r}")
    return value


def _json_object(text: str) -> dict[str, Any]:
    """A JSON object, for argparse."""
    try:
        value = json.loads(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be valid JSON") from None
    if not isinstance(value, dict):
        raise argparse.ArgumentTypeError("must be a JSON object")
    return value


def _with_extra_body(
    completion: Callable[..., Any], extra_body: dict[str, Any] | None
) -> Callable[..., Any]:
    """``completion`` with ``extra_body`` merged into each call's own ``extra_body``."""
    if not extra_body:
        return completion

    def call(**kwargs: Any) -> Any:
        merged = {**extra_body, **kwargs.get("extra_body", {})}
        return completion(**{**kwargs, "extra_body": merged})

    return call


def _view(args: argparse.Namespace, say: Callable[[str], None]) -> int:
    """Write the trace page; exit 2 when an input cannot be read."""
    titles: dict[str, str] = {}
    if args.knowledge is not None:
        try:
            titles = {entry.id: entry.title for entry in load_markdown_knowledge(args.knowledge)}
        except OSError as exc:
            print(f"cannot read {args.knowledge}: {type(exc).__name__}", file=sys.stderr)
            return 2
    runs = []
    for index, path in enumerate(args.inputs):
        try:
            runs.append(load_run(path, index, titles=titles))
        except OSError as exc:
            print(f"cannot read {path}: {type(exc).__name__}", file=sys.stderr)
            return 2
    # A clashing label gains its folder, then its extension, then its whole path.
    for name in (
        lambda path: f"{path.parent.name}/{path.stem}",
        lambda path: f"{path.parent.name}/{path.name}",
        str,
    ):
        names = [run.label for run in runs]
        for run, path in zip(runs, args.inputs, strict=True):
            if names.count(run.label) > 1:
                run.label = name(path)
    pair_triage(runs)
    page = render_page(runs, generated_at=datetime.now(UTC))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(page, encoding="utf-8")
    for run in runs:
        noun = "message" if run.kind == "live" else "case"
        noun += "" if len(run.cases) == 1 else "s"
        say(f"{run.label}: {run.kind}, {len(run.cases)} {noun}")
        for warning in run.warnings:
            say(f"  warning: {warning}")
    say(f"wrote {args.out}")
    return 0


def _write(path: Path | None, payload: dict[str, object]) -> None:
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _report_errors(
    say: Callable[[str], None], errors: Sequence[str], cases: int, rates: str = "accuracies"
) -> None:
    """The collapsed error lines, and what the rates above them cover."""
    if not errors:
        return
    answered = cases - len(errors)
    say("")
    if answered:
        say(f"{rates} cover only the {answered} of {cases} cases that were answered")
    else:
        say(f"answered 0 of {cases} cases: nothing was scored")
    say("why cases were not answered:")
    for line in summarize_errors(errors):
        say(f"  {line}")


def main(
    argv: Sequence[str] | None = None,
    *,
    completion: Callable[..., Any] | None = None,
    sleep: Callable[[float], object] = time.sleep,
    stdout: TextIO | None = None,
    embedding: Callable[..., Any] | None = None,
) -> int:
    """Run one evaluation command.

    ``completion`` replaces ``litellm.completion`` and ``embedding`` replaces
    ``litellm.embedding`` (for tests).
    """
    try:
        return _main(argv, completion=completion, sleep=sleep, stdout=stdout, embedding=embedding)
    except OutOfCredits as exc:
        # A billing error ends the run: every later case would hit it too.
        print(f"eval stopped: the provider is {exc}", file=sys.stderr)
        print("add credits or switch the key or model, then run the eval again", file=sys.stderr)
        return 2


def _main(
    argv: Sequence[str] | None,
    *,
    completion: Callable[..., Any] | None,
    sleep: Callable[[float], object],
    stdout: TextIO | None,
    embedding: Callable[..., Any] | None = None,
) -> int:
    out = stdout or sys.stdout
    args = _parser().parse_args(argv)
    if args.command == "view":
        return _view(args, lambda text: print(text, file=out))
    try:
        raw = completion if completion is not None else load_completion()
    except ImportError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    # Inside the retry, so a retried call's tokens are counted too.
    meter = UsageMeter(_with_extra_body(raw, args.extra_body))
    # A free-tier key runs out within one eval: wait out a 429 rather than score it.
    call = RateLimitRetry(meter, sleep=sleep)
    config = load_config(args.config)
    voice_from = args.config.name if config.voice.enabled else None
    if getattr(args, "voice", None) is not None:
        # Validated against the client's languages like its own [voice].
        config = dataclasses.replace(config, voice=load_voice(args.voice))
        voice_from = args.voice.name
    cases = load_golden_set(
        args.golden,
        config,
        require_every_language=args.require_every_language,
        answerable_only=getattr(args, "answerable_only", False),
    )
    meta = {
        "evaluated_at": datetime.now(UTC).date().isoformat(),
        "golden_set": args.golden.name,
        "model": args.model,
    }

    def say(text: str = "") -> None:
        print(text, file=out)

    if args.command == "triage":
        classifier = RetryingClassifier(
            LiteLLMClassifier(config, model=args.model, completion=call, api_base=args.api_base),
            attempts=args.attempts,
            sleep=sleep,
        )
        triage_records: list[dict[str, object]] = []
        header = run_header("triage", {**meta, "cases": len(cases)})

        def keep_triage(case: GoldenCase, signals: TriageSignals | None, error: str | None) -> None:
            triage_records.append(triage_record(case, signals, error, config.triage, meter.take()))

        meter.take()
        metrics = evaluate_triage(classifier, cases, config.triage, keep_triage)
        summary = triage_summary(
            metrics,
            classifier=classifier.name,
            threshold=config.triage.confidence_threshold,
            cases=len(cases),
        )
        rows = [
            (name, str(counts.support), percentage(counts.precision), percentage(counts.recall))
            for name, counts in sorted(metrics.per_category.items())
        ]
        say(format_table(rows, ("category", "cases", "precision", "recall")))
        say()
        say(f"category accuracy {percentage(metrics.category_accuracy)}")
        say(f"language accuracy {percentage(metrics.language_accuracy)}")
        say(f"executive recall  {percentage(metrics.executive_recall)} (the gate: 100.0%)")
        say(f"errors            {len(metrics.errors)}")
        for case_id, expected, actual in sorted(metrics.tier_misses):
            say(f"tier miss         {case_id}: expected {expected}, got {actual}")
        _report_errors(say, metrics.errors, len(cases))
        _write(args.out, {**meta, **summary})
        if args.records is not None:
            write_records(args.records, header, triage_records)
        return 0 if metrics.passes_executive_gate() else 1

    if args.command == "groundedness":
        entries = load_markdown_knowledge(args.knowledge)
        if args.min_score is not None:
            min_score, chosen_by = args.min_score, "--min-score"
        elif config.knowledge.min_score is not None:
            min_score, chosen_by = config.knowledge.min_score, "knowledge.min_score"
        else:
            min_score, chosen_by = DEFAULT_MIN_SCORE, "the default"
        whole = config.knowledge.answering == "whole"
        keyword = InMemoryRetriever(entries)
        inner: Retriever = keyword
        vectors: VectorStore | None = None
        if args.embedding_model and not whole:
            try:
                raw_embedding = embedding if embedding is not None else load_embedding()
            except ImportError as exc:
                print(str(exc), file=sys.stderr)
                return 2
            vectors = VectorStore(
                LiteLLMEmbedder(
                    model=args.embedding_model,
                    embedding=RateLimitRetry(raw_embedding, sleep=sleep),
                    api_base=args.api_base,
                    client_id=client_id(config),
                )
            )
            unembedded = vectors.sync(entries)
            if unembedded:
                print(
                    f"eval stopped: {unembedded} knowledge entries could not be embedded",
                    file=sys.stderr,
                )
                return 2
            inner = HybridView(keyword, vectors, min_score)
        retriever = RecordingRetriever(inner)
        generator = LiteLLMGenerator(
            model=args.model,
            completion=call,
            api_base=args.api_base,
            client_id=client_id(config),
        )
        if whole:
            # Every entry is the context: nothing is retrieved, so nothing is recorded.
            handler = GroundedAnswer.whole_knowledge(config, entries, generator)
        else:
            handler = GroundedAnswer(retriever, generator, min_score=min_score)
        judge = LiteLLMJudge(
            config, model=args.judge_model, completion=call, api_base=args.api_base
        )
        answer_records: list[dict[str, object]] = []
        header = run_header(
            "groundedness",
            {
                **meta,
                "judge_model": args.judge_model,
                "min_score": min_score,
                "answering": config.knowledge.answering,
                "retrieval": "whole" if whole else "hybrid" if vectors else "keyword",
                "embedding_model": args.embedding_model if vectors else None,
                "voice": voice_from,
                "knowledge": args.knowledge.name,
                "knowledge_entries": len(entries),
                "cases": len(answerable_cases(cases)),
            },
        )

        hits: list[bool] = []

        def keep_answer(outcome: GroundednessCase) -> None:
            if outcome.case.entries and not whole:
                given = [
                    p for p in retriever.last if p.score >= min_score or p.phrase_match or p.floored
                ][:HYBRID_LIMIT]
                hits.append(any(p.entry.id in outcome.case.entries for p in given))
            answer_records.append(
                groundedness_record(outcome, retriever.last, min_score, meter.take(), config=config)
            )
            retriever.last = ()

        meter.take()
        grounded = evaluate_groundedness(
            handler, judge, cases, config, {entry.id: entry for entry in entries}, keep_answer
        )
        summary = groundedness_summary(
            grounded,
            generator=f"litellm:{args.model}",
            judge=f"litellm:{args.judge_model}",
            cases=len(answerable_cases(cases)),
        )
        if whole:
            tokens = WholeKnowledge(entries).tokens
            say(f"answering from the whole knowledge (about {tokens} tokens, knowledge.answering)")
        else:
            say(f"min score {min_score:.2f} ({chosen_by})")
        hit_rate = top3_hit_rate(hits)
        if not whole:
            say(
                f"top-3 hit rate {percentage(hit_rate)} "
                f"({sum(hits)} of {len(hits)} labelled cases had a right entry in the top "
                f"{HYBRID_LIMIT})"
            )
        fallbacks = vectors.fallbacks if vectors is not None else 0
        if fallbacks:
            say(f"embedding fallbacks {fallbacks}: those questions were answered by keyword alone")
        gate_text = "" if args.max_answer_rate is not None else " (the gate: 90.0%)"
        say(f"correctness {percentage(grounded.correctness)}{gate_text}")
        say(f"judged {grounded.judged}, grounded {grounded.grounded}, refused {grounded.refused}")
        gate = "" if args.min_answer_rate is None else f" (the gate: {args.min_answer_rate:.1%})"
        say(
            f"answer rate {percentage(grounded.answer_rate)} ({grounded.judged} of "
            f"{grounded.total} answerable cases answered; a hand-off is a miss){gate}"
        )
        rate = grounded.answer_rate
        rate_passed = args.min_answer_rate is None or (
            rate is not None and rate >= args.min_answer_rate
        )
        too_many = (
            args.max_answer_rate is not None and rate is not None and rate > args.max_answer_rate
        )
        if args.max_answer_rate is not None:
            say(
                f"hand-off gate: at most {args.max_answer_rate:.1%} answered, "
                f"{'failed' if too_many else 'passed'}"
            )
        summary = {
            **summary,
            "min_answer_rate": args.min_answer_rate,
            "answer_rate_gate_passed": rate_passed,
            "max_answer_rate": args.max_answer_rate,
            "hand_off_gate_passed": None if args.max_answer_rate is None else not too_many,
            "retrieval": "whole" if whole else "hybrid" if vectors else "keyword",
            "embedding_model": args.embedding_model if vectors else None,
            "embedding_fallbacks": fallbacks,
            "top3_hit_rate": _rounded_share(hit_rate),
            "top3_labelled": len(hits),
            "top3_hits": sum(hits),
        }
        _report_errors(say, grounded.errors, len(answerable_cases(cases)), "correctness")
        not_passed = [*grounded.ungrounded, *grounded.failures]
        if not_passed:
            say()
            say("why cases did not pass:")
            for line in summarize_errors(not_passed):
                say(f"  {line}")
        _write(
            args.out,
            {**meta, "min_score": min_score, "answering": config.knowledge.answering, **summary},
        )
        phrased = set(grounded.phrase_matched)
        _write(
            args.answers_out,
            {
                "answers": [
                    {"id": i, "similarity": s, "passed": p, "phrase_match": i in phrased}
                    for i, s, p in grounded.answers
                ]
            },
        )
        if args.records is not None:
            write_records(args.records, header, answer_records)
        if args.max_answer_rate is not None:
            return 0 if not too_many and not grounded.errors and not fallbacks else 1
        return 0 if grounded.passes_gate() and rate_passed and not fallbacks else 1

    plain = LiteLLMClassifier(config, model=args.model, completion=call, api_base=args.api_base)
    answered, errors = classify_once(plain, cases)
    triage_rows = sweep_triage_threshold(answered, config.triage)
    say(
        format_table(
            [
                (
                    f"{row['threshold']:.2f}",
                    percentage(row["executive_recall"]),
                    percentage(row["answered_share"]),
                    str(int(row["missed_executive"] or 0)),
                )
                for row in triage_rows
            ],
            ("threshold", "executive recall", "auto-answered", "missed executive"),
        )
    )
    _report_errors(say, errors, len(cases))
    payload: dict[str, object] = {
        **meta,
        "cases": len(cases),
        "answered": len(answered),
        "errors": len(errors),
        "error_messages": errors,
        "triage_sweep": triage_rows,
    }
    if args.answers is not None:
        loaded = json.loads(args.answers.read_text(encoding="utf-8"))
        answers = [
            (str(item["id"]), float(item["similarity"]), bool(item["passed"]))
            for item in loaded["answers"]
        ]
        # Written before phrase matches existed, an answer has no "phrase_match".
        phrased = {str(item["id"]) for item in loaded["answers"] if item.get("phrase_match")}
        answer_rows = sweep_answer_threshold(answers, phrase_matched=phrased)
        say()
        say(
            format_table(
                [
                    (
                        f"{row['threshold']:.2f}",
                        str(int(row["answered"])),
                        percentage(row["precision"]),
                        str(int(row["wrong_answers"])),
                    )
                    for row in answer_rows
                ],
                ("min score", "answered", "precision", "wrong answers"),
            )
        )
        payload["answer_sweep"] = answer_rows
    _write(args.out, payload)
    return 1 if errors else 0
