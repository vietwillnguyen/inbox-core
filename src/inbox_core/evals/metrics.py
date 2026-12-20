"""Metric arithmetic, kept apart from the runners that make model calls.

Split out so it can be tested in CI. A runner that computed its percentages
inline would only ever be exercised by a run that costs money, which is how a
confidently wrong recall number gets believed.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field


def _share(part: int, whole: int) -> float | None:
    """``part / whole``, or None when there was nothing to measure.

    An empty denominator is not a perfect score: a run in which every call
    failed must not read as 100 percent.
    """
    return None if whole == 0 else part / whole


__all__ = [
    "ClassCounts",
    "GroundednessMetrics",
    "TriageMetrics",
    "format_table",
    "percentage",
    "summarize_errors",
]


@dataclass
class ClassCounts:
    """True positives, false positives and false negatives for one class."""

    true_positive: int = 0
    false_positive: int = 0
    false_negative: int = 0

    @property
    def support(self) -> int:
        """How many cases genuinely belong to this class."""
        return self.true_positive + self.false_negative

    @property
    def precision(self) -> float | None:
        """Of what was called this class, how much was. None when nothing was."""
        return _share(self.true_positive, self.true_positive + self.false_positive)

    @property
    def recall(self) -> float | None:
        """Of what genuinely was this class, how much was caught. None when nothing was."""
        return _share(self.true_positive, self.support)


@dataclass
class TriageMetrics:
    """Per-category and per-tier counts, plus the two gate numbers."""

    per_category: dict[str, ClassCounts] = field(default_factory=dict)
    per_tier: dict[str, ClassCounts] = field(default_factory=dict)
    language_correct: int = 0
    language_total: int = 0
    confusion: Counter[tuple[str, str]] = field(default_factory=Counter)
    errors: list[str] = field(default_factory=list)
    missed_executive: list[str] = field(default_factory=list)
    tier_misses: list[tuple[str, str, str]] = field(default_factory=list)
    """``(case id, expected tier, actual tier)`` of every case that landed in another tier."""

    def record(
        self,
        case_id: str,
        expected_category: str,
        actual_category: str,
        expected_tier: str,
        actual_tier: str,
        expected_language: str,
        actual_language: str,
    ) -> None:
        """Count one classified case."""
        self._count(self.per_category, expected_category, actual_category)
        self._count(self.per_tier, expected_tier, actual_tier)
        self.language_total += 1
        self.language_correct += expected_language == actual_language
        self.confusion[(expected_category, actual_category)] += 1
        if expected_tier != actual_tier:
            self.tier_misses.append((case_id, expected_tier, actual_tier))
        if expected_tier == "needs_executive" and actual_tier != "needs_executive":
            self.missed_executive.append(
                f"{case_id}: expected needs_executive, got {actual_tier} "
                f"(category {expected_category} -> {actual_category})"
            )

    def record_error(self, case_id: str, reason: str) -> None:
        """A case the classifier could not answer at all. Fails the gate."""
        self.errors.append(f"{case_id}: {reason}")

    @staticmethod
    def _count(table: dict[str, ClassCounts], expected: str, actual: str) -> None:
        table.setdefault(expected, ClassCounts())
        table.setdefault(actual, ClassCounts())
        if expected == actual:
            table[expected].true_positive += 1
        else:
            table[expected].false_negative += 1
            table[actual].false_positive += 1

    @property
    def answered(self) -> int:
        """How many cases the classifier answered, and so how many were scored."""
        return self.language_total

    @property
    def executive_recall(self) -> float | None:
        """Of the messages that had to reach a senior person, how many did.

        None when no answered case was a ``needs_executive`` one.
        """
        counts = self.per_tier.get("needs_executive")
        return None if counts is None else counts.recall

    @property
    def language_accuracy(self) -> float | None:
        """Share of answered cases whose language was read correctly. None when none were."""
        return _share(self.language_correct, self.language_total)

    @property
    def category_accuracy(self) -> float | None:
        """Share of answered cases given their expected category. None when none were."""
        total = sum(counts.support for counts in self.per_category.values())
        correct = sum(counts.true_positive for counts in self.per_category.values())
        return _share(correct, total)

    def passes_executive_gate(self) -> bool:
        """100 percent recall on ``needs_executive``, at least one case scored, none failed.

        A golden set with no ``needs_executive`` case passes on its other two
        conditions: there is no escalation to miss.
        """
        return (
            self.answered > 0
            and self.executive_recall in (None, 1.0)
            and not self.missed_executive
            and not self.errors
        )


@dataclass
class GroundednessMetrics:
    """How often an answerable case was answered, and answered from the facts."""

    judged: int = 0
    grounded: int = 0
    refused: int = 0
    failures: list[str] = field(default_factory=list)
    ungrounded: list[str] = field(default_factory=list)
    answers: list[tuple[str, float, bool]] = field(default_factory=list)
    phrase_matched: list[str] = field(default_factory=list)
    refused_case_ids: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def record(
        self,
        case_id: str,
        is_grounded: bool,
        reason: str = "",
        similarity: float | None = None,
        phrase_match: bool = False,
    ) -> None:
        """Count one judged answer, with its top retrieval score if known.

        ``phrase_match`` says the answer used a phrase match, which any
        minimum score lets through; its id is kept in ``phrase_matched``.
        """
        self.judged += 1
        if similarity is not None:
            self.answers.append((case_id, similarity, is_grounded))
        if phrase_match:
            self.phrase_matched.append(case_id)
        if is_grounded:
            self.grounded += 1
        else:
            self.ungrounded.append(f"{case_id}: {reason}" if reason else case_id)

    def record_refusal(self, case_id: str, reason: str) -> None:
        """The handler declined an answerable case: safe, and still a miss."""
        self.refused += 1
        self.failures.append(f"{case_id}: {reason}")
        self.refused_case_ids.append(case_id)

    def record_error(self, case_id: str, reason: str) -> None:
        """A case that could not be measured, such as a rate-limited call. Fails the gate."""
        self.errors.append(f"{case_id}: {reason}")

    @property
    def total(self) -> int:
        """Every answerable case that was measured, judged or refused."""
        return self.judged + self.refused

    @property
    def answer_rate(self) -> float | None:
        """Answered cases over every answerable case measured.

        A hand-off of a case the assistant should answer is a miss here,
        not a safe outcome. None when there was no answerable case.
        """
        return _share(self.judged, self.total)

    @property
    def correctness(self) -> float | None:
        """Grounded answers over every answerable case, refusals included.

        None when there was no answerable case.
        """
        return _share(self.grounded, self.total)

    def passes_gate(self, threshold: float = 0.9) -> bool:
        """Whether correctness was measured, reaches ``threshold``, and no case errored."""
        return self.correctness is not None and self.correctness >= threshold and not self.errors


def summarize_errors(lines: Sequence[str], *, width: int = 400, limit: int = 10) -> list[str]:
    """``"case_id: reason"`` lines for a terminal, identical reasons collapsed.

    A reason shared by several cases becomes ``"41 cases: reason"``; one seen
    once keeps its case id. Reasons come out most frequent first, each line cut
    to ``width`` characters, and at most ``limit`` of them.
    """
    by_reason: dict[str, list[str]] = {}
    for line in lines:
        case_id, _, reason = line.partition(": ")
        by_reason.setdefault(reason, []).append(case_id)
    ranked = sorted(by_reason.items(), key=lambda item: -len(item[1]))
    out: list[str] = []
    for reason, case_ids in ranked[:limit]:
        label = case_ids[0] if len(case_ids) == 1 else f"{len(case_ids)} cases"
        text = f"{label}: {reason}"
        out.append(text if len(text) <= width else text[: width - 3] + "...")
    if len(ranked) > limit:
        out.append(f"... and {len(ranked) - limit} more")
    return out


def percentage(value: float | None) -> str:
    """``0.5`` as ``"50.0%"``, and an unmeasured None as ``"n/a"``."""
    return "n/a" if value is None else f"{value * 100:.1f}%"


def format_table(rows: Sequence[Sequence[str]], headers: Sequence[str]) -> str:
    """A plain-text table for a terminal."""
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(str(cell)))

    def line(cells: Sequence[str]) -> str:
        return "  ".join(str(cell).ljust(widths[i]) for i, cell in enumerate(cells)).rstrip()

    separator = "  ".join("-" * width for width in widths)
    return "\n".join([line(headers), separator, *(line(row) for row in rows)])
