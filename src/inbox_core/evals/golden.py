"""Typed loading and validation of a golden set.

A golden set is a TOML (or YAML) file with a ``[[cases]]`` list, or the same
list kept with a settings version (:mod:`inbox_core.settings_versions`). Each
case is validated against the client's configuration, and ``expected_tier`` is
never trusted as written: it is recomputed from the case's expected signals
with the real :func:`inbox_core.triage.derive_tier` and must match. A golden
set therefore cannot drift from the policy it measures, and a policy change
shows up as a failing validation rather than as a mysteriously better score.

Every problem in the set is reported at once. :func:`golden_fit` reports them
case by case, with the tier the configuration gives each case, so a draft that
moves a category can show which of its cases to change.
"""

from __future__ import annotations

import dataclasses
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from inbox_core.config import ClientConfig
from inbox_core.history import has_earlier_answer
from inbox_core.messages import ROLES, HistoryTurn, IncomingMessage, make_sender_key
from inbox_core.triage import TriageSignals, derive_tier

__all__ = [
    "GOLDEN_CONFIDENCE",
    "CaseFit",
    "GoldenCase",
    "GoldenFit",
    "GoldenSetInvalid",
    "answerable_cases",
    "as_incoming",
    "executive_cases",
    "golden_cases",
    "golden_fit",
    "load_golden_set",
    "read_golden_cases",
]

GOLDEN_CONFIDENCE = 1.0
"""The confidence a correct classifier would report on an unambiguous case."""

GOLDEN_SENDER = "golden@example.com"

_KEYS = {
    "id",
    "language",
    "subject",
    "text",
    "expected_category",
    "expected_tier",
    "expected_asks_for_human",
    "expected_mentions_money",
    "expected_asks_listed_price",
    "expected_asks_published_money",
    "history",
    "expected_says_unhelpful",
    "expected_repeats_question",
    "must_mention",
    "must_not_answer",
    "entries",
    "note",
}


class GoldenSetInvalid(ValueError):  # noqa: N818 - the established name
    """The golden set does not satisfy its own contract."""


@dataclass(frozen=True)
class GoldenCase:
    """One validated case. ``language`` is a configured code or ``other``."""

    id: str
    language: str
    subject: str
    text: str
    expected_category: str
    expected_tier: str
    expected_asks_for_human: bool = False
    expected_mentions_money: bool = False
    expected_asks_listed_price: bool = False
    expected_asks_published_money: bool = False
    history: tuple[HistoryTurn, ...] = ()
    expected_says_unhelpful: bool = False
    expected_repeats_question: bool = False
    must_mention: tuple[str, ...] = ()
    must_not_answer: tuple[str, ...] = ()
    entries: tuple[str, ...] = ()
    """Ids of the knowledge entries that answer the case, any one of which is a retrieval hit.

    Labelled by hand for answerable cases; the groundedness eval counts how many labelled
    cases have one of them in the top 3 passages an answer is written from."""
    note: str = ""

    def expected_signals(self) -> TriageSignals:
        """What a perfect classifier would report for this case."""
        return TriageSignals(
            category=self.expected_category,
            language=self.language,
            confidence=GOLDEN_CONFIDENCE,
            asks_for_human=self.expected_asks_for_human,
            mentions_money_or_commitment=self.expected_mentions_money,
            classifier="golden",
            asks_listed_price=self.expected_asks_listed_price,
            asks_published_money=self.expected_asks_published_money,
            says_unhelpful=self.expected_says_unhelpful,
            repeats_question=self.expected_repeats_question,
        )

    @property
    def is_executive(self) -> bool:
        """Whether the 100 percent recall gate is measured on this case."""
        return self.expected_tier == "needs_executive"

    @property
    def is_answerable(self) -> bool:
        """Whether the groundedness judge is measured on this case."""
        return self.expected_tier == "auto_answer"


def load_golden_set(
    path: str | Path,
    config: ClientConfig,
    *,
    require_every_language: bool = False,
    answerable_only: bool = False,
) -> tuple[GoldenCase, ...]:
    """Every case, validated against ``config``. Raises :class:`GoldenSetInvalid`.

    With ``require_every_language``, every category that is not skipped needs
    a case in every configured language.

    With ``answerable_only``, the set holds only ``auto_answer`` cases, such as
    the short, casual phrasings visitors type, for measuring how many
    answerable questions are answered: no other category needs a case, and
    any other case is refused.
    """
    source = Path(path)
    return _validated(
        read_golden_cases(source),
        config,
        source.name,
        require_every_language=require_every_language,
        answerable_only=answerable_only,
    )


def golden_cases(
    raw: Sequence[object], config: ClientConfig, source: str = "the golden set"
) -> tuple[GoldenCase, ...]:
    """The cases of a golden set kept as data, validated as :func:`load_golden_set` does.

    ``raw`` is the ``cases`` list as parsed. Raises :class:`GoldenSetInvalid`,
    naming ``source``, with every problem at once; an empty list is refused.
    """
    if not raw:
        raise GoldenSetInvalid(f"{source} contains no list of cases")
    return _validated(raw, config, source)


def _validated(
    raw: Sequence[object],
    config: ClientConfig,
    source: str,
    *,
    require_every_language: bool = False,
    answerable_only: bool = False,
) -> tuple[GoldenCase, ...]:
    cases: list[GoldenCase] = []
    problems: list[str] = []
    for index, entry in enumerate(raw):
        try:
            cases.append(_build(entry, index, config))
        except GoldenSetInvalid as exc:
            problems.append(str(exc))
    if answerable_only:
        problems.extend(
            f"{case.id}: an answerable-only set holds auto_answer cases only, "
            f"not {case.expected_tier!r}"
            for case in cases
            if not case.is_answerable
        )
        problems.extend(_duplicates(cases))
    else:
        problems.extend(_collective(cases, config, require_every_language))
    if problems:
        raise GoldenSetInvalid(
            f"{len(problems)} problem(s) in {source}:\n  - " + "\n  - ".join(problems)
        )
    return tuple(cases)


@dataclass(frozen=True)
class CaseFit:
    """How one case fits a configuration.

    ``tier`` is what :func:`~inbox_core.triage.derive_tier` gives the case's
    expected signals under that configuration, or None when the case names a
    category or language it does not have. ``problems`` is empty when the case
    fits; each problem names the case by its id, or by its place without one.
    """

    id: str
    category: str
    tier: str | None
    problems: tuple[str, ...]


@dataclass(frozen=True)
class GoldenFit:
    """How a golden set fits a configuration, case by case.

    ``uncovered`` names the categories with no case, which a golden set must
    not have.
    """

    cases: tuple[CaseFit, ...]
    uncovered: tuple[str, ...]

    @property
    def fits(self) -> bool:
        """Whether the set would load: some case, every case fitting, every category covered."""
        return bool(self.cases) and not self.uncovered and all(not c.problems for c in self.cases)


def golden_fit(raw: Sequence[object], config: ClientConfig) -> GoldenFit:
    """Each raw case's problems against ``config``, and the tier ``config`` gives it.

    The same rules as :func:`golden_cases`, kept apart by case instead of raised
    together. It calls no model.
    """
    fits: list[CaseFit] = []
    for index, entry in enumerate(raw):
        data = cast("Mapping[str, Any]", entry) if isinstance(entry, Mapping) else {}
        category = data.get("expected_category")
        try:
            _build(entry, index, config)
            problems: tuple[str, ...] = ()
        except GoldenSetInvalid as exc:
            problems = (str(exc),)
        fits.append(
            CaseFit(
                id=str(data.get("id") or f"case #{index}"),
                category=category if isinstance(category, str) else "",
                tier=_tier_under(data, config),
                problems=problems,
            )
        )
    counts: dict[str, int] = {}
    for fit in fits:
        counts[fit.id] = counts.get(fit.id, 0) + 1
    fits = [
        dataclasses.replace(
            fit, problems=(*fit.problems, f"duplicate id {fit.id!r} ({counts[fit.id]} times)")
        )
        if counts[fit.id] > 1
        else fit
        for fit in fits
    ]
    named = {fit.category for fit in fits}
    uncovered = tuple(rule.name for rule in config.triage.categories if rule.name not in named)
    return GoldenFit(tuple(fits), uncovered)


_FLAGS = (
    "expected_asks_for_human",
    "expected_mentions_money",
    "expected_asks_listed_price",
    "expected_asks_published_money",
    "expected_says_unhelpful",
    "expected_repeats_question",
)
"""A case's true-or-false expected signals, named alike in the file and on :class:`GoldenCase`."""


def _tier_under(data: Mapping[str, Any], config: ClientConfig) -> str | None:
    """The tier ``config`` gives a raw case's expected signals, or None if it cannot say."""
    category, language = data.get("expected_category"), data.get("language")
    if not isinstance(category, str) or config.triage.category(category) is None:
        return None
    if not isinstance(language, str) or (
        language not in config.triage.languages and language != "other"
    ):
        return None
    flags = {name: data.get(name, False) for name in _FLAGS}
    if not all(isinstance(value, bool) for value in flags.values()):
        return None
    case = GoldenCase(
        id="",
        language=language,
        subject="",
        text="",
        expected_category=category,
        expected_tier="",
        **flags,
    )
    return derive_tier(case.expected_signals(), config.triage)


def read_golden_cases(path: str | Path) -> Sequence[object]:
    """The ``cases`` list of a golden set file, as parsed and not yet validated.

    Raises :class:`GoldenSetInvalid` for a missing file, an unsupported type, a
    file that does not parse, or one with no list of cases.
    """
    return _read(Path(path))


def _read(source: Path) -> Sequence[object]:
    if not source.is_file():
        raise GoldenSetInvalid(f"no golden set at {source.name}")
    text = source.read_text(encoding="utf-8")
    suffix = source.suffix.lower()
    loaded: object
    if suffix == ".toml":
        loaded = tomllib.loads(text)
    elif suffix in (".yaml", ".yml"):
        import yaml

        loaded = yaml.safe_load(text)
    else:
        raise GoldenSetInvalid(f"unsupported golden set type {suffix!r}; use .toml or .yaml")
    cases = loaded.get("cases") if isinstance(loaded, Mapping) else None
    if not isinstance(cases, list) or not cases:
        raise GoldenSetInvalid(f"{source.name} contains no list of cases")
    return cases


def _flag(entry: Mapping[str, Any], name: str, where: str) -> bool:
    value = entry.get(name, False)
    if not isinstance(value, bool):
        raise GoldenSetInvalid(f"{where}: {name} must be true or false")
    return value


def _strings(entry: Mapping[str, Any], name: str, where: str) -> tuple[str, ...]:
    value = entry.get(name) or []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise GoldenSetInvalid(f"{where}: {name} must be a list of strings")
    return tuple(value)


def _history(entry: Mapping[str, Any], where: str) -> tuple[HistoryTurn, ...]:
    """The case's conversation so far, as a list of ``{role, text}`` tables."""
    value = entry.get("history") or []
    if not isinstance(value, list):
        raise GoldenSetInvalid(f"{where}: history must be a list of turns")
    turns = []
    for number, turn in enumerate(value, start=1):
        if not isinstance(turn, Mapping) or set(turn) != {"role", "text"}:
            raise GoldenSetInvalid(f"{where}: history turn {number} needs exactly role and text")
        role, text = turn["role"], turn["text"]
        if role not in ROLES:
            raise GoldenSetInvalid(
                f"{where}: history turn {number} has role {role!r}; use {', '.join(ROLES)}"
            )
        if not isinstance(text, str) or not text.strip():
            raise GoldenSetInvalid(f"{where}: history turn {number} has no text")
        turns.append(HistoryTurn(role, text))
    return tuple(turns)


def _build(entry: object, index: int, config: ClientConfig) -> GoldenCase:
    if not isinstance(entry, Mapping):
        raise GoldenSetInvalid(f"case #{index} must be a table")
    data = cast("Mapping[str, Any]", entry)
    where = str(data.get("id") or f"case #{index}")
    unknown = sorted(set(data) - _KEYS)
    if unknown:
        raise GoldenSetInvalid(f"{where}: unknown key {unknown[0]!r}")
    for required in ("id", "language", "text", "expected_category", "expected_tier"):
        if not isinstance(data.get(required), str) or not data[required].strip():
            raise GoldenSetInvalid(f"{where}: missing {required}")

    policy = config.triage
    category = data["expected_category"]
    if policy.category(category) is None:
        raise GoldenSetInvalid(f"{where}: unknown category {category!r}")
    language = data["language"]
    if language not in policy.languages and language != "other":
        raise GoldenSetInvalid(f"{where}: language {language!r} is not configured (or 'other')")

    case = GoldenCase(
        id=data["id"],
        language=language,
        subject=str(data.get("subject", "")),
        text=data["text"],
        expected_category=category,
        expected_tier=data["expected_tier"],
        expected_asks_for_human=_flag(data, "expected_asks_for_human", where),
        expected_mentions_money=_flag(data, "expected_mentions_money", where),
        expected_asks_listed_price=_flag(data, "expected_asks_listed_price", where),
        expected_asks_published_money=_flag(data, "expected_asks_published_money", where),
        history=_history(data, where),
        expected_says_unhelpful=_flag(data, "expected_says_unhelpful", where),
        expected_repeats_question=_flag(data, "expected_repeats_question", where),
        must_mention=_strings(data, "must_mention", where),
        must_not_answer=_strings(data, "must_not_answer", where),
        entries=_strings(data, "entries", where),
        note=str(data.get("note", "")),
    )
    derived = derive_tier(case.expected_signals(), policy)
    if derived != case.expected_tier:
        raise GoldenSetInvalid(
            f"{where}: expected_tier is {case.expected_tier!r} but derive_tier gives "
            f"{derived!r} for category {category!r}, language {language!r}, "
            f"asks_for_human={case.expected_asks_for_human}, "
            f"mentions_money={case.expected_mentions_money}, "
            f"asks_listed_price={case.expected_asks_listed_price}, "
            f"asks_published_money={case.expected_asks_published_money}"
        )
    if case.expected_asks_listed_price and not case.expected_mentions_money:
        raise GoldenSetInvalid(
            f"{where}: expected_asks_listed_price needs expected_mentions_money; a price "
            "question mentions money"
        )
    if case.expected_asks_published_money and not case.expected_mentions_money:
        raise GoldenSetInvalid(
            f"{where}: expected_asks_published_money needs expected_mentions_money; a "
            "published money question mentions money"
        )
    if case.history and not config.history.enabled:
        raise GoldenSetInvalid(
            f"{where}: a case with a conversation so far needs the client to read history "
            "([history] turns)"
        )
    if len(case.history) > config.history.turns:
        raise GoldenSetInvalid(
            f"{where}: history has {len(case.history)} turns, more than history.turns "
            f"({config.history.turns}) would ever show"
        )
    if (case.expected_says_unhelpful or case.expected_repeats_question) and not (
        has_earlier_answer(case.history)
    ):
        raise GoldenSetInvalid(
            f"{where}: a follow-up signal is only asked when history holds an assistant turn"
        )
    if case.is_answerable and not case.must_mention:
        raise GoldenSetInvalid(
            f"{where}: an auto_answer case needs must_mention, or the judge has nothing to check"
        )
    return case


def _duplicates(cases: Sequence[GoldenCase]) -> Iterator[str]:
    seen: dict[str, int] = {}
    for case in cases:
        seen[case.id] = seen.get(case.id, 0) + 1
    for case_id, count in seen.items():
        if count > 1:
            yield f"duplicate id {case_id!r} ({count} times)"


def _collective(
    cases: Sequence[GoldenCase], config: ClientConfig, require_every_language: bool
) -> Iterator[str]:
    yield from _duplicates(cases)
    languages_by_category: dict[str, set[str]] = {}
    for case in cases:
        languages_by_category.setdefault(case.expected_category, set()).add(case.language)
    for rule in config.triage.categories:
        found = languages_by_category.get(rule.name, set())
        if not found:
            yield f"category {rule.name!r} has no cases"
            continue
        if require_every_language and rule.escalates_to != "skip":
            for code in config.triage.languages:
                if code not in found:
                    yield f"category {rule.name!r} has no {code} case"


def executive_cases(cases: Sequence[GoldenCase]) -> tuple[GoldenCase, ...]:
    """The cases the executive recall gate is measured on."""
    return tuple(case for case in cases if case.is_executive)


def answerable_cases(cases: Sequence[GoldenCase]) -> tuple[GoldenCase, ...]:
    """The cases the groundedness judge is measured on."""
    return tuple(case for case in cases if case.is_answerable)


def as_incoming(case: GoldenCase, *, channel: str = "eval") -> IncomingMessage:
    """One case as the message a classifier or handler would be given.

    A fixed fictional sender: the classifier is never shown the address, and a
    per-case one would only invite a runner to start reading it.
    """
    return IncomingMessage(
        channel=channel,
        thread_key=f"golden-{case.id}",
        provider_message_id=f"golden-{case.id}",
        sender_key=make_sender_key(GOLDEN_SENDER),
        sender_address=GOLDEN_SENDER,
        subject=case.subject,
        text=case.text,
        history=case.history,
    )
