"""Per-case JSON Lines records of an eval run, for reading answers one by one.

The summaries written by ``--out`` hold numbers and case ids only. A records
file (``--records``) is the other half: one JSON object per golden case, with
the case's text, what was expected, what the model said, the retrieved
entries, the answer, the judge's verdict and its one-sentence reason, and the
case's latency and tokens. Its first line is a ``"type": "run"`` header with
the run's metadata; every other line is a ``"type": "case"`` record.

Records hold the golden set's message text and the model's answers, so treat a
records file like the golden set itself. Error reasons are the same redacted
reasons the summary carries, never a provider's raw response or a key.

The file is written once, when the run ends, so a run stopped by a billing
error leaves no partial file, as it leaves no summary.
"""

from __future__ import annotations

import importlib.metadata
import json
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from inbox_core.checks import check_reply
from inbox_core.config import ClientConfig, TriagePolicy
from inbox_core.evals.golden import GoldenCase
from inbox_core.evals.runners import GroundednessCase
from inbox_core.knowledge import Passage, Retriever
from inbox_core.triage import TriageDecision, TriageSignals, decide

__all__ = [
    "RECORDS_VERSION",
    "RecordingRetriever",
    "UsageMeter",
    "groundedness_record",
    "inbox_core_commit",
    "run_header",
    "triage_record",
    "write_records",
]

RECORDS_VERSION = 1
"""Bumped only when a field changes meaning; new fields are added without a bump."""


def _usage_numbers(response: Any) -> tuple[int, int]:
    """Prompt and completion tokens from a response object or dict; 0 when absent."""
    if isinstance(response, dict):
        usage = response.get("usage")
    else:
        usage = getattr(response, "usage", None)
    if usage is None:
        return 0, 0

    def number(name: str) -> int:
        value = usage.get(name) if isinstance(usage, dict) else getattr(usage, name, None)
        return int(value) if isinstance(value, int | float) else 0

    return number("prompt_tokens"), number("completion_tokens")


class UsageMeter:
    """Wraps ``completion`` to count calls and tokens, read per case with :meth:`take`.

    Cases run one after another, so what was counted since the previous
    :meth:`take` is one case's cost. ``latency_ms`` is that case's wall time,
    retries and their backoff included.
    """

    def __init__(
        self, completion: Callable[..., Any], *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._completion = completion
        self._clock = clock
        self._reset(self._clock())

    def _reset(self, now: float) -> None:
        self._calls = 0
        self._prompt = 0
        self._completion_tokens = 0
        self._started = now

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        """One ``completion`` call, counted."""
        self._calls += 1
        response = self._completion(*args, **kwargs)
        prompt, completion = _usage_numbers(response)
        self._prompt += prompt
        self._completion_tokens += completion
        return response

    def take(self) -> dict[str, int]:
        """The calls, tokens and milliseconds since the last take, then start again."""
        now = self._clock()
        taken = {
            "latency_ms": round((now - self._started) * 1000),
            "calls": self._calls,
            "prompt_tokens": self._prompt,
            "completion_tokens": self._completion_tokens,
        }
        self._reset(now)
        return taken


class RecordingRetriever:
    """A :class:`Retriever` that keeps its latest results, below the minimum score too.

    A refused case returns no sources, so the near misses that explain the
    refusal are only visible here.
    """

    def __init__(self, inner: Retriever) -> None:
        self._inner = inner
        self.last: tuple[Passage, ...] = ()

    def search(self, query: str, *, limit: int) -> Sequence[Passage]:
        """The inner retriever's passages, remembered until the next search."""
        self.last = ()
        found = self._inner.search(query, limit=limit)
        self.last = tuple(found)
        return found


def inbox_core_commit() -> str | None:
    """The inbox-core commit that is running, when it can be told; else None.

    From pip's record of a ``git+`` install, else from the checkout the
    package is imported from.
    """
    try:
        direct = importlib.metadata.distribution("inbox-core").read_text("direct_url.json")
    except importlib.metadata.PackageNotFoundError:
        direct = None
    if direct:
        commit = json.loads(direct).get("vcs_info", {}).get("commit_id")
        if isinstance(commit, str) and commit:
            return commit
    try:
        found = subprocess.run(  # noqa: S603 - fixed arguments
            ["git", "-C", str(Path(__file__).parent), "rev-parse", "HEAD"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    commit = found.stdout.strip()
    return commit if found.returncode == 0 and commit else None


def run_header(command: str, meta: Mapping[str, object]) -> dict[str, object]:
    """The first line of a records file: what ran, on what, and when."""
    try:
        version: str | None = importlib.metadata.version("inbox-core")
    except importlib.metadata.PackageNotFoundError:
        version = None
    return {
        "type": "run",
        "records_version": RECORDS_VERSION,
        "command": command,
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "inbox_core_version": version,
        "inbox_core_commit": inbox_core_commit(),
        **meta,
    }


def _case_fields(case: GoldenCase) -> dict[str, object]:
    return {
        "type": "case",
        "id": case.id,
        "language": case.language,
        "subject": case.subject,
        "text": case.text,
        "note": case.note,
    }


def triage_record(
    case: GoldenCase,
    signals: TriageSignals | None,
    error: str | None,
    policy: TriagePolicy,
    usage: Mapping[str, int],
) -> dict[str, object]:
    """One classified case: expected, predicted, whether each part was right."""
    expected = {
        "category": case.expected_category,
        "tier": case.expected_tier,
        "language": case.language,
        "asks_for_human": case.expected_asks_for_human,
        "mentions_money": case.expected_mentions_money,
        "asks_listed_price": case.expected_asks_listed_price,
    }
    if case.history:
        expected["says_unhelpful"] = case.expected_says_unhelpful
        expected["repeats_question"] = case.expected_repeats_question
    predicted: dict[str, object] | None = None
    correct: dict[str, bool] | None = None
    if signals is not None:
        decision = decide(signals, policy)
        predicted = {
            "category": decision.category,
            "tier": decision.tier,
            "language": decision.language,
            "confidence": round(float(decision.confidence), 4),
            "asks_for_human": decision.asks_for_human,
            "mentions_money": decision.mentions_money_or_commitment,
            "asks_listed_price": decision.asks_listed_price,
        }
        if case.history:
            predicted["says_unhelpful"] = decision.says_unhelpful
            predicted["repeats_question"] = decision.repeats_question
        correct = {
            "category": decision.category == case.expected_category,
            "tier": decision.tier == case.expected_tier,
            "language": decision.language == case.language,
        }
    return {
        **_case_fields(case),
        "expected": expected,
        "predicted": predicted,
        "correct": correct,
        # Unclassified counts as missed, as the executive gate counts it.
        "missed_executive": case.is_executive
        and (predicted is None or predicted["tier"] != "needs_executive"),
        "error": error,
        **usage,
    }


def groundedness_record(
    outcome: GroundednessCase,
    retrieved: Sequence[Passage],
    min_score: float,
    usage: Mapping[str, int],
    *,
    config: ClientConfig | None = None,
) -> dict[str, object]:
    """One answered (or refused) case: its retrieval, answer, post-checks and verdict.

    A retrieved passage is ``used`` when the answer was written from it (it is
    one of the reply's sources), not merely when it scored above ``min_score``.

    With ``config``, ``checks`` holds the outcomes of the post-checks the
    pipeline runs on every reply (see :mod:`inbox_core.checks`), so an answer
    the judge passes but the pipeline would hand off shows as such; it is
    empty for a refusal. Without ``config`` there is no ``checks`` field.
    """
    case, result, verdict = outcome.case, outcome.result, outcome.verdict
    used = {source.id for source in result.sources}
    judge: dict[str, object] | None = None
    if verdict is not None:
        judge = {
            "passes": verdict.passes,
            "grounded": verdict.grounded,
            "mentioned": verdict.mentioned,
            "violations": list(verdict.violations),
            "reasoning": verdict.reasoning,
        }
    checks: dict[str, object] = {}
    if config is not None:
        checks["checks"] = []
        if result.outcome == "reply":
            # The groundedness eval answers as if triage were right, as the runner does,
            # and the pipeline checks the reply with its sign-off.
            decision = TriageDecision(**vars(case.expected_signals()), tier="auto_answer")
            checks["checks"] = list(
                check_reply(result.signed_text, result.sources, decision, config).outcomes
            )
    return {
        **_case_fields(case),
        "expected": {
            "category": case.expected_category,
            "tier": case.expected_tier,
            "must_mention": list(case.must_mention),
            "must_not_answer": list(case.must_not_answer),
        },
        "outcome": outcome.outcome,
        "reason": outcome.reason,
        "answer": result.signed_text if result.outcome == "reply" else None,
        "handler_reason": result.reason,
        "cited": [source.id for source in result.sources],
        "min_score": min_score,
        "retrieved": [
            {
                "id": passage.entry.id,
                "title": passage.entry.title,
                "url": passage.entry.url,
                "score": round(passage.score, 4),
                "used": passage.entry.id in used,
                "phrase_match": passage.phrase_match,
            }
            for passage in retrieved
        ],
        "judge": judge,
        **checks,
        **usage,
    }


def write_records(
    path: Path, header: Mapping[str, object], records: Sequence[Mapping[str, object]]
) -> None:
    """The header line, then one line per record, replacing ``path`` at once."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(item, ensure_ascii=False) for item in (header, *records)]
    partial = path.with_name(f".{path.name}.partial")
    partial.write_text("\n".join(lines) + "\n", encoding="utf-8")
    partial.replace(path)
