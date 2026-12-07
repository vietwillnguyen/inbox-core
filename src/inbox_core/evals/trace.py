"""Trace pages: every case of an eval run, or every live message, as a tree.

``python -m inbox_core.evals view`` reads eval records files (``--records``,
see :mod:`inbox_core.evals.records`) and live audit records (a
:class:`inbox_core.pipeline.JsonlAuditSink` file, or a service log holding
:class:`inbox_core.pipeline.LoggingAuditSink` lines) and writes one
self-contained HTML file: no server, no external assets, nothing fetched.

Each input is a run. Each case or message expands into a tree: the message,
its triage category and tier, the knowledge entries retrieval returned with
their scores, the answer or why it was handed off, the payment and price
post-checks, and the judge's verdict. A groundedness run is joined, case by
case, to the triage run of the same golden set and commit that started
closest to it, so a case the judge passes but triage would hand off shows as
such. Two runs can be compared side by side, showing the cases whose outcome
changed.

Reading is tolerant: an unknown ``records_version``, missing fields and
unknown fields are accepted and reported as warnings on the page, and a line
that is not JSON is skipped and counted. A trace page holds whatever its
inputs hold: an eval records file holds the golden set's message text and
the answers, so keep the page where you keep the records. Live audit records
hold ids and decisions only, so a live page shows no message text.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

from inbox_core.evals.records import RECORDS_VERSION

__all__ = [
    "Run",
    "load_run",
    "pair_triage",
    "render_page",
]

Node = dict[str, Any]
"""One line of a case's tree: ``label``, and optionally ``value``, ``tone``,
``block`` (long text), ``href``, ``meta`` and ``children``."""

_HEADLINE = 160
_LIVE_OUTCOMES = {
    "answered": "answered",
    "answer_held": "held",
    "handed_off": "handed_off",
    "incomplete": "error",
}
_LABELS = {
    "passed": "passed",
    "failed": "failed",
    "handed_off": "handed off",
    "error": "error",
    "answered": "answered",
    "held": "held",
    "other": "other",
}


@dataclass
class Run:
    """One input file, read: its kind, what ran, and its cases as trees."""

    id: str
    label: str
    kind: str
    meta: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    header: dict[str, Any] = field(default_factory=dict)
    records: list[dict[str, Any]] = field(default_factory=list)
    cases: list[dict[str, Any]] = field(default_factory=list)
    paired_with: str = ""

    def to_json(self) -> dict[str, Any]:
        """What the page's script reads."""
        return {
            "id": self.id,
            "label": self.label,
            "kind": self.kind,
            "meta": [list(item) for item in self.meta],
            "warnings": self.warnings,
            "paired_with": self.paired_with,
            "cases": self.cases,
        }


def _node(label: str, value: object = None, **extra: Any) -> Node:
    node: Node = {"label": label}
    if value is not None and value != "":
        node["value"] = str(value)
    node.update({key: item for key, item in extra.items() if item not in (None, "", [])})
    return node


def _yes(flag: object) -> str:
    if flag is None:
        return "unknown"
    return "yes" if flag else "no"


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _score(value: object) -> str:
    number = _number(value)
    return "?" if number is None else f"{number:.2f}"


def _headline(text: str) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= _HEADLINE else flat[: _HEADLINE - 1] + "…"


def _parse_lines(path: Path) -> tuple[list[dict[str, Any]], int]:
    """Every JSON object in ``path``, one per line, and how many JSON-looking lines failed.

    A line may be a bare object or a log line ending in ``audit {...}``, as
    :class:`inbox_core.pipeline.LoggingAuditSink` writes it.
    """
    found: list[dict[str, Any]] = []
    bad = 0
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith(("{", "[")):
            body = line
        else:
            at = line.find("audit {")
            if at < 0:
                continue
            body = line[at + len("audit ") :]
        try:
            item = json.loads(body)
        except json.JSONDecodeError:
            bad += 1
            continue
        if isinstance(item, dict):
            found.append(item)
        else:
            bad += 1
    return found, bad


def _kind_of(items: Sequence[Mapping[str, Any]]) -> str:
    for item in items:
        if item.get("type") == "run" and item.get("command") in ("triage", "groundedness"):
            return str(item["command"])
    for item in items:
        if "message_id" in item and "decision" in item:
            return "live"
        if "predicted" in item:
            return "triage"
        if "retrieved" in item or "judge" in item:
            return "groundedness"
    return "unknown"


def load_run(path: Path, index: int, *, titles: Mapping[str, str] | None = None) -> Run:
    """Read one records or audit file as run number ``index``.

    ``titles`` maps knowledge entry ids to titles, for live audit records,
    which hold ids only.
    """
    items, bad = _parse_lines(path)
    kind = _kind_of(items)
    run = Run(id=f"r{index}", label=path.stem, kind=kind)
    if bad:
        run.warnings.append(f"skipped {bad} line(s) that were not JSON objects")
    if kind == "live":
        run.records = [item for item in items if "message_id" in item and "decision" in item]
        _read_live(run, titles or {})
        return run
    headers = [item for item in items if item.get("type") == "run"]
    run.header = headers[0] if headers else {}
    run.records = [item for item in items if item.get("type", "case") == "case"]
    if not headers:
        run.warnings.append("no run header line: what ran is unknown")
    version = run.header.get("records_version")
    if headers and version != RECORDS_VERSION:
        run.warnings.append(
            f"records_version {version!r}, this viewer reads {RECORDS_VERSION}: "
            "fields it does not know are not shown"
        )
    if kind == "unknown":
        run.warnings.append("neither eval records nor audit records were found")
    _read_meta(run)
    for record in run.records:
        if kind == "triage":
            run.cases.append(_triage_case(record))
        elif kind == "groundedness":
            run.cases.append(_groundedness_case(record))
    return run


def _read_meta(run: Run) -> None:
    header = run.header
    commit = _text(header.get("inbox_core_commit"))
    wanted = [
        ("command", header.get("command")),
        ("started", header.get("started_at")),
        ("model", header.get("model")),
        ("judge model", header.get("judge_model")),
        ("golden set", header.get("golden_set")),
        ("knowledge", header.get("knowledge")),
        ("knowledge entries", header.get("knowledge_entries")),
        ("min score", header.get("min_score")),
        ("cases", header.get("cases")),
        ("inbox-core", header.get("inbox_core_version")),
        ("commit", commit[:12] if commit else None),
    ]
    run.meta = [(name, str(value)) for name, value in wanted if value not in (None, "")]
    declared = header.get("cases")
    if isinstance(declared, int) and declared != len(run.records):
        run.warnings.append(f"the header says {declared} cases, the file holds {len(run.records)}")


def _message_node(record: Mapping[str, Any]) -> Node:
    children = []
    subject = _text(record.get("subject"))
    if subject:
        children.append(_node("subject", subject))
    children.append(_node("language", record.get("language") or "unknown"))
    note = _text(record.get("note"))
    if note:
        children.append(_node("note", note, tone="muted"))
    return _node("Message", block=_text(record.get("text")), children=children, open=True)


def _cost_node(record: Mapping[str, Any]) -> Node | None:
    parts = []
    latency = _number(record.get("latency_ms"))
    if latency is not None:
        parts.append(f"{latency / 1000:.1f} s")
    calls = _number(record.get("calls"))
    if calls is not None:
        parts.append(f"{int(calls)} call(s)")
    prompt = _number(record.get("prompt_tokens"))
    completion = _number(record.get("completion_tokens"))
    if prompt is not None or completion is not None:
        parts.append(f"{int(prompt or 0)} + {int(completion or 0)} tokens")
    return _node("Cost", " · ".join(parts), tone="muted") if parts else None


def _base_case(record: Mapping[str, Any], outcome: str) -> dict[str, Any]:
    expected = record.get("expected")
    expected = expected if isinstance(expected, dict) else {}
    return {
        "key": str(record.get("id") or "?"),
        "group": "",
        "language": str(record.get("language") or ""),
        "category": str(expected.get("category") or ""),
        "outcome": outcome,
        "outcome_label": _LABELS[outcome],
        "headline": _headline(_text(record.get("text"))),
        "flags": [],
        "tree": [],
    }


_TRIAGE_FIELDS = (
    ("category", "category"),
    ("tier", "tier"),
    ("language", "language"),
    ("asks for a person", "asks_for_human"),
    ("mentions money", "mentions_money"),
    ("asks a listed price", "asks_listed_price"),
)


def _triage_case(record: Mapping[str, Any]) -> dict[str, Any]:
    predicted = record.get("predicted")
    correct = record.get("correct")
    if not isinstance(predicted, dict):
        outcome = "error"
    elif isinstance(correct, dict) and correct and all(correct.values()):
        outcome = "passed"
    else:
        outcome = "failed"
    case = _base_case(record, outcome)
    tree: list[Node] = [_message_node(record)]
    expected = record.get("expected")
    expected = expected if isinstance(expected, dict) else {}
    if isinstance(predicted, dict):
        rows = []
        for label, name in _TRIAGE_FIELDS:
            if name not in predicted and name not in expected:
                continue
            got, want = predicted.get(name), expected.get(name)
            shown = got if isinstance(got, str) else _yes(got)
            wanted = want if isinstance(want, str) else _yes(want)
            if name in expected and got != want:
                rows.append(_node(label, f"{shown} (expected {wanted})", tone="bad"))
            else:
                rows.append(_node(label, shown, tone="good" if name in expected else None))
        confidence = _number(predicted.get("confidence"))
        if confidence is not None:
            rows.append(_node("confidence", f"{confidence:.2f}"))
        tier = _text(predicted.get("tier"))
        category = _text(predicted.get("category"))
        tone = "good" if outcome == "passed" else "bad"
        tree.append(_node("Triage", f"{category} → {tier}", tone=tone, children=rows, open=True))
        if tier and tier != "auto_answer":
            case["flags"].append({"text": f"triage: {tier}", "tone": "muted"})
    else:
        tree.append(_node("Triage", "not classified", tone="bad"))
    if record.get("missed_executive"):
        tree.append(_node("Missed needs_executive", "a person had to see this", tone="bad"))
        case["flags"].append({"text": "missed executive", "tone": "bad"})
    error = _text(record.get("error"))
    if error:
        tree.append(_node("Error", error, tone="bad"))
    cost = _cost_node(record)
    if cost:
        tree.append(cost)
    case["tree"] = tree
    return case


def _retrieval_node(
    retrieved: object, min_score: object, titles: Mapping[str, str] | None = None
) -> Node:
    if not isinstance(retrieved, list):
        return _node("Retrieval", "not recorded", tone="muted")
    entries = [item for item in retrieved if isinstance(item, dict)]
    used = sum(1 for item in entries if item.get("used"))
    floor = _number(min_score)
    summary = f"{len(entries)} retrieved, {used} used"
    if floor is not None:
        summary += f" (min score {floor:.2f})"
    children = []
    for item in entries:
        entry_id = str(item.get("id") or "?")
        title = _text(item.get("title")) or (titles or {}).get(entry_id, "")
        url = _text(item.get("url"))
        children.append(
            _node(
                _score(item.get("score")),
                title or entry_id,
                meta=entry_id if title else None,
                href=url if url.startswith(("https://", "http://")) else None,
                tone="good" if item.get("used") else "muted",
                mono_label=True,
            )
        )
    tone = "good" if used else "warn"
    return _node("Retrieval", summary, tone=tone, children=children, open=True)


def _checks_node(checks: object) -> Node:
    if not isinstance(checks, list):
        return _node("Post-checks", "not recorded", tone="muted")
    if not checks:
        return _node("Post-checks", "not run: there was no reply to check", tone="muted")
    children = []
    worst = "good"
    for item in checks:
        name, _, outcome = str(item).partition(":")
        if outcome == "unstated":
            tone, what = "bad", "unstated: no cited entry states it, a person is told"
            worst = "bad"
        elif outcome == "stated":
            tone, what = "good", "stated in a cited entry"
        else:
            tone, what = "muted", outcome or "?"
        children.append(_node(name, what, tone=tone))
    summary = "would hand off" if worst == "bad" else "pass"
    return _node("Post-checks", summary, tone=worst, children=children, open=worst == "bad")


def _groundedness_case(record: Mapping[str, Any]) -> dict[str, Any]:
    raw = _text(record.get("outcome"))
    outcome = {"passed": "passed", "failed": "failed", "refused": "handed_off"}.get(raw, "error")
    case = _base_case(record, outcome)
    expected = record.get("expected")
    expected = expected if isinstance(expected, dict) else {}
    tree: list[Node] = [_message_node(record)]
    wanted = [
        _node("category", expected.get("category")),
        _node("tier", expected.get("tier")),
    ]
    for fact in expected.get("must_mention") or []:
        wanted.append(_node("must mention", fact))
    for fact in expected.get("must_not_answer") or []:
        wanted.append(_node("must not answer", fact))
    tree.append(
        _node(
            "Expected",
            f"{expected.get('category') or '?'} → {expected.get('tier') or '?'}",
            children=wanted,
        )
    )
    tree.append(_retrieval_node(record.get("retrieved"), record.get("min_score")))
    answer = record.get("answer")
    handler_reason = _text(record.get("handler_reason"))
    if isinstance(answer, str) and answer:
        tree.append(_node("Answer", block=answer, tone="good", open=True))
    else:
        tree.append(_node("Handed off", handler_reason or _text(record.get("reason")), tone="warn"))
    checks = record.get("checks")
    tree.append(_checks_node(checks))
    if isinstance(checks, list) and any(str(item).endswith(":unstated") for item in checks):
        case["flags"].append({"text": "post-check would hand off", "tone": "bad"})
    tree.append(_judge_node(record.get("judge"), _text(record.get("reason")), raw))
    cost = _cost_node(record)
    if cost:
        tree.append(cost)
    case["tree"] = tree
    return case


def _judge_node(judge: object, reason: str, outcome: str) -> Node:
    if not isinstance(judge, dict):
        if outcome == "refused":
            return _node("Judge", "not asked: there was no answer", tone="muted")
        return _node("Judge", reason or "no verdict", tone="bad" if reason else "muted")
    passes = bool(judge.get("passes"))
    children = [_node("grounded", _yes(judge.get("grounded")), tone=_tone(judge.get("grounded")))]
    mentioned = judge.get("mentioned")
    if isinstance(mentioned, dict):
        for fact, said in mentioned.items():
            children.append(_node("mentions", f"{fact}: {_yes(said)}", tone=_tone(said)))
    for violation in judge.get("violations") or []:
        children.append(_node("violation", violation, tone="bad"))
    reasoning = _text(judge.get("reasoning"))
    if reasoning:
        children.append(_node("reasoning", block=reasoning, open=True))
    value = "passes" if passes else f"fails: {reason}" if reason else "fails"
    return _node("Judge", value, tone="good" if passes else "bad", children=children, open=True)


def _tone(flag: object) -> str:
    return "good" if flag else "bad"


def _read_live(run: Run, titles: Mapping[str, str]) -> None:
    run.records.sort(key=lambda item: str(item.get("at") or ""))
    conversations = {(item.get("channel"), item.get("thread_key")) for item in run.records}
    first = str(run.records[0].get("at") or "") if run.records else ""
    last = str(run.records[-1].get("at") or "") if run.records else ""
    run.meta = [
        ("source", "live audit records"),
        ("messages", str(len(run.records))),
        ("conversations", str(len(conversations))),
    ]
    if first:
        run.meta.append(("from", f"{_when(first)} UTC"))
        run.meta.append(("to", f"{_when(last)} UTC"))
    if any("retrieved" not in item for item in run.records):
        run.warnings.append(
            "some records were written before retrieval was recorded: "
            "their retrieval and post-checks show as not recorded"
        )
    if not run.records:
        run.warnings.append("no audit records were found")
    for record in run.records:
        run.cases.append(_live_case(record, titles))
    # Conversations in the order they started, each one's messages in order.
    started: dict[str, str] = {}
    for case in run.cases:
        started.setdefault(case["group"], case["at"])
    run.cases.sort(key=lambda case: (started[case["group"]], case["group"], case["at"]))


def _when(at: str) -> str:
    """An audit ``at`` (ISO, naive UTC) to the second, readably."""
    return at.replace("T", " ")[:19]


def _live_case(record: Mapping[str, Any], titles: Mapping[str, str]) -> dict[str, Any]:
    decision = _text(record.get("decision"))
    outcome = _LIVE_OUTCOMES.get(decision, "other")
    conversation = record.get("conversation_id")
    thread = _text(record.get("thread_key"))
    channel = _text(record.get("channel"))
    where = f"conversation {conversation if conversation is not None else thread}"
    reason = _text(record.get("reason"))
    category, tier = _text(record.get("category")), _text(record.get("tier"))
    case: dict[str, Any] = {
        "key": _text(record.get("message_id")) or "?",
        "group": f"{where} · {channel}" if channel else where,
        "at": _text(record.get("at")),
        "language": "",
        "category": category,
        "outcome": outcome,
        "outcome_label": decision.replace("_", " ") or "unknown",
        "headline": reason or _text(record.get("held_because")),
        "flags": [],
    }
    message = [
        _node("at", f"{_when(case['at'])} UTC" if case["at"] else None),
        _node("channel", channel),
        _node("thread", thread),
        _node("conversation", conversation),
    ]
    guard = _text(record.get("guard"))
    if guard:
        message.append(_node("guard", guard, tone="warn"))
    tree: list[Node] = [
        _node(
            "Message",
            case["key"],
            children=[item for item in message if "value" in item],
            meta="text is never audited",
        )
    ]
    confidence = _number(record.get("confidence"))
    triage = [
        _node("confidence", f"{confidence:.2f}" if confidence is not None else None),
        _node("classifier", record.get("classifier")),
    ]
    tree.append(
        _node(
            "Triage",
            f"{category or '?'} → {tier or '?'}" if category or tier else "not reached",
            tone="good" if tier == "auto_answer" else "muted",
            children=[item for item in triage if "value" in item],
            open=True,
        )
    )
    handler = _text(record.get("handler"))
    if handler or "retrieved" in record:
        retrieval = _retrieval_node(record.get("retrieved"), None, titles)
        if retrieval.get("value") == "0 retrieved, 0 used" and not handler:
            retrieval = _node("Retrieval", "no handler ran", tone="muted")
        tree.append(retrieval)
    decision_tone = {"answered": "good", "held": "warn", "handed_off": "warn", "error": "bad"}
    tree.append(
        _node(
            "Decision",
            decision.replace("_", " ") or "unknown",
            tone=decision_tone.get(outcome, "muted"),
            children=[
                item
                for item in (
                    _node("reason", reason),
                    _node("handler", handler),
                    _node("held because", record.get("held_because")),
                )
                if "value" in item
            ],
            open=True,
        )
    )
    if handler:
        tree.append(_checks_node(record.get("checks")))
    checks = record.get("checks")
    if isinstance(checks, list) and any(str(item).endswith(":unstated") for item in checks):
        case["flags"].append({"text": "post-check handed off", "tone": "bad"})
    sources = [str(item) for item in record.get("sources") or []]
    delivery = [
        _node("mode", record.get("mode")),
        _node("delivery", record.get("delivery")),
        _node(
            "sources",
            ", ".join(f"{s} ({titles[s]})" if s in titles else s for s in sources) or None,
        ),
        _node("tags", ", ".join(str(t) for t in record.get("tags") or []) or None),
        _node(
            "notifications", ", ".join(str(n) for n in record.get("notifications") or []) or None
        ),
        _node(
            "failed steps",
            ", ".join(str(f) for f in record.get("handoff_failures") or []) or None,
            tone="bad",
        ),
    ]
    delivered = _text(record.get("delivery"))
    if delivered and outcome == "handed_off":
        delivered = f"holding message {delivered}"
    tree.append(
        _node(
            "Delivery",
            delivered or "nothing sent",
            children=[item for item in delivery if "value" in item],
        )
    )
    case["tree"] = tree
    return case


_STARTED = re.compile(r"^\d{4}-\d{2}-\d{2}T")


def _started(run: Run) -> datetime | None:
    value = _text(run.header.get("started_at"))
    if not _STARTED.match(value):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def pair_triage(runs: Sequence[Run]) -> None:
    """Join each groundedness run to its closest triage run, case by case.

    The triage run must name the same golden set, commit and model; of those,
    the one that started closest is taken. A case is joined only when both
    runs hold it with the same id and text, so a changed golden set never
    joins the wrong message. Each joined case gains a ``Triage`` node, and a
    flag when the predicted tier is not ``auto_answer``: the judge passed an
    answer the live pipeline would never have written.
    """
    triage = [run for run in runs if run.kind == "triage"]
    for run in runs:
        if run.kind != "groundedness":
            continue
        same = [
            other
            for other in triage
            if all(
                other.header.get(key) == run.header.get(key)
                for key in ("golden_set", "inbox_core_commit", "model")
            )
        ]
        start = _started(run)
        if not same or start is None:
            continue
        timed = [(other, _started(other)) for other in same]
        best = min(
            (pair for pair in timed if pair[1] is not None),
            key=lambda pair: abs((pair[1] - start).total_seconds()),  # type: ignore[operator]
            default=None,
        )
        if best is None:
            continue
        other = best[0]
        by_id = {str(record.get("id")): record for record in other.records}
        joined = 0
        for record, case in zip(run.records, run.cases, strict=True):
            match = by_id.get(str(record.get("id")))
            if match is None or match.get("text") != record.get("text"):
                continue
            joined += 1
            _join_triage(case, match, other.label)
        if joined:
            run.paired_with = other.label
            run.meta.append(("triage from", f"{other.label} ({joined} cases joined)"))


def _join_triage(case: dict[str, Any], triage: Mapping[str, Any], label: str) -> None:
    predicted = triage.get("predicted")
    if isinstance(predicted, dict):
        tier = _text(predicted.get("tier"))
        category = _text(predicted.get("category"))
        confidence = _number(predicted.get("confidence"))
        right = tier == "auto_answer"
        children = [_node("from run", label, tone="muted")]
        if confidence is not None:
            children.append(_node("confidence", f"{confidence:.2f}"))
        expected = case["category"]
        same_category = not expected or category == expected
        if not same_category:
            children.append(
                _node("category", f"{category}, the golden set expects {expected}", tone="warn")
            )
        if not right:
            children.append(
                _node(
                    "live",
                    "this message would be handed to a person at triage, never answered",
                    tone="bad",
                )
            )
            case["flags"].append({"text": f"triage: {tier}", "tone": "bad"})
        node = _node(
            "Triage",
            f"{category} → {tier}",
            tone="bad" if not right else "good" if same_category else "warn",
            children=children,
            open=not right or not same_category,
        )
    else:
        node = _node(
            "Triage",
            f"not classified in {label}: {_text(triage.get('error')) or 'no prediction'}",
            tone="bad",
        )
        case["flags"].append({"text": "triage: unclassified", "tone": "bad"})
    case["tree"].insert(1, node)


def _script_json(value: object) -> str:
    """``value`` as JSON that is safe inside a ``<script>`` element."""
    return (
        json.dumps(value, ensure_ascii=False)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace(chr(0x2028), "\\u2028")
        .replace(chr(0x2029), "\\u2029")
    )


def _html_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )


def render_page(runs: Iterable[Run], *, title: str, generated_at: datetime) -> str:
    """The whole page: the template with the runs embedded as JSON."""
    template = resources.files("inbox_core.evals").joinpath("trace.html").read_text("utf-8")
    data = {
        "title": title,
        "generated_at": generated_at.astimezone(UTC).isoformat(timespec="seconds"),
        "runs": [run.to_json() for run in runs],
    }
    head, tail = template.split("__DATA__")
    return head.replace("__TITLE__", _html_escape(title)) + _script_json(data) + tail
