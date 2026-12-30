"""What the inbox-core tab's console shows, read from files the service already keeps.

The console is run-time only: every view is built on demand from

- the audit record (:class:`inbox_core.pipeline.AuditRecord`), for *why this
  reply* and the Overview's counts;
- the sync status file that ``python -m inbox_core.knowledge sync --status``
  writes, for the Knowledge view;
- the delivery modes and the client's configuration the service started with.

None of it holds message text: audit records are ids, categories and counts by
construction, and each reader below copies only the fields it knows, so a
record with an extra field is read without echoing it. An unreadable or
missing file is a view that says so, never an error.

**Who answers and Assistant (with its identity card).** Those pages read the client's
configuration and change nothing. *Try a message* runs
:meth:`inbox_core.pipeline.Pipeline.try_message`,
a dry run that sends, stores and audits nothing. A new name or icon is, like a
source link, only *recorded* (:class:`IdentityRequests`) for the operator to
apply as a reviewed configuration change.

**Sources by link.** A link an administrator adds is only *recorded* as a
request (:class:`SourceRequests`). Nothing is fetched and no configuration is
written: the operator adds the source to the client's configuration by
hand. Turning a request into a reviewed change is not built yet.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import threading
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from inbox_core.config import (
    AGENT_ICONS,
    MAX_AGENT_NAME,
    ClientConfig,
    KnowledgeSource,
    agent_problems,
)
from inbox_core.delivery import ModeChoice, mode_origin
from inbox_core.knowledge import is_public_url
from inbox_core.pipeline import HISTORY_UNAVAILABLE, UNAVAILABLE
from inbox_core.quick_replies import QUICK_REPLY
from inbox_core.store import IDENTITY
from inbox_core.trial import Trial

__all__ = [
    "ADMIN_ROLE",
    "AuditReader",
    "IdentityRequests",
    "SourceRequestError",
    "SourceRequests",
    "identity_view",
    "jsonl_audit_reader",
    "knowledge_view",
    "memory_audit_reader",
    "overview_view",
    "responses_view",
    "trial_view",
    "why_view",
]

logger = logging.getLogger("inbox_core.chatwoot")

ADMIN_ROLE = "administrator"
"""Chatwoot's name for an account's administrators, the only people who see the Assistant views."""

AuditReader = Callable[[], list[dict[str, Any]] | None]
"""Recent audit records as plain dictionaries, or None when none are being kept."""

MAX_AUDIT_BYTES = 16 * 1024 * 1024
"""How much of the end of the audit file is read for one view."""

NOT_COUNTED = frozenset({"duplicate", "person_replied", "busy", "incomplete"})
"""Decisions that are no new visitor message: a retry, an echo or a staff reply."""

_FIELDS_TEXT = (
    "at",
    "channel",
    "thread_key",
    "category",
    "tier",
    "decision",
    "reason",
    "mode",
    "mode_from",
    "delivery",
    "held_because",
    "guard",
    "classifier",
)


def memory_audit_reader(records: Callable[[], Iterable[Any]]) -> AuditReader:
    """Read the records an in-memory sink holds (for tests and demos)."""

    def read() -> list[dict[str, Any]] | None:
        return [_clean(record.to_dict()) for record in records()]

    return read


def jsonl_audit_reader(path: Path, *, limit: int = MAX_AUDIT_BYTES) -> AuditReader:
    """Read the end of a JSON-lines audit file; None until the file exists."""

    def read() -> list[dict[str, Any]] | None:
        try:
            with path.open("rb") as handle:
                handle.seek(0, 2)
                size = handle.tell()
                handle.seek(max(0, size - limit))
                raw = handle.read()
        except OSError:
            return None
        lines = raw.split(b"\n")
        if size > limit:
            lines = lines[1:]  # the first line is cut mid-record
        found: list[dict[str, Any]] = []
        for line in lines:
            if not line.strip():
                continue
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict):
                found.append(_clean(data))
        return found

    return read


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _strings(value: object) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _clean(data: Mapping[str, Any]) -> dict[str, Any]:
    """Only the fields this module reads, each of its own type."""
    clean: dict[str, Any] = {name: _text(data.get(name)) for name in _FIELDS_TEXT}
    confidence = data.get("confidence")
    clean["confidence"] = (
        float(confidence)
        if isinstance(confidence, int | float) and not isinstance(confidence, bool)
        else None
    )
    for name in ("sources", "handoff_failures", "notifications", "checks", "tags"):
        clean[name] = _strings(data.get(name))
    clean["history_recorded"] = "history_turns" in data
    clean["history_turns"] = _count(data.get("history_turns"))
    clean["history_answers"] = _count(data.get("history_answers"))
    retrieved = []
    for entry in data.get("retrieved") or []:
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            score = entry.get("score")
            retrieved.append(
                {
                    "id": entry["id"],
                    "score": float(score) if isinstance(score, int | float) else 0.0,
                    "used": entry.get("used") is True,
                }
            )
    clean["retrieved"] = retrieved
    clean["check"] = data.get("check") is True
    return clean


def _moment(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text).replace(tzinfo=None)
    except ValueError:
        return None


def _words(text: str) -> str:
    return text.replace("_", " ")


def _history_text(record: Mapping[str, Any]) -> str:
    if HISTORY_UNAVAILABLE in record["tags"]:
        return "The conversation so far could not be read, so a person was asked."
    if not record["history_recorded"]:
        return "Not recorded for this message."
    turns, answers = record["history_turns"], record["history_answers"]
    if not turns:
        return "No earlier messages were read for this message."
    read = f"Read {turns} earlier message{'s' if turns != 1 else ''}"
    if not answers:
        return f"{read}, none of them an answer from the assistant."
    return f"{read}, including {answers} answer{'s' if answers != 1 else ''} from the assistant."


def _mode_origin(mode_from: str) -> str:
    layer, _, level = mode_from.partition(" ")
    if layer not in ("override", "client") or not level:
        return ""
    return mode_origin(layer, level)


def _step(
    key: str,
    title: str,
    result: str,
    *,
    code: bool,
    items: Sequence[Mapping[str, Any]] = (),
    tone: str = "",
) -> dict[str, Any]:
    return {
        "key": key,
        "title": title,
        "result": result,
        "decided_by": "code" if code else "model" if key == "triage" else "record",
        "tone": tone,
        "items": list(items),
    }


def _why_message(record: Mapping[str, Any], titles: Mapping[str, str]) -> dict[str, Any]:
    guard = record["guard"]
    category = record["category"]
    confidence = record["confidence"]
    classifier = record["classifier"]
    # The pipeline records the same fallback decision when it never asked a
    # model (a guard hand-off, unreadable history, an identity question), so
    # only the classifier field says whether a model's answer is on the record.
    model_asked = (
        classifier not in ("", IDENTITY, UNAVAILABLE) and HISTORY_UNAVAILABLE not in record["tags"]
    )
    if classifier == UNAVAILABLE:
        triage = "The model could not be reached."
    elif model_asked and category:
        said = f"The model reported {_words(category)}"
        if confidence is not None:
            said += f" at {round(confidence * 100)}%"
        triage = said + "."
    else:
        triage = "Not triaged."
    tier = record["tier"]
    used = {entry["id"] for entry in record["retrieved"] if entry["used"]}
    knowledge_items = [
        {
            "id": entry["id"],
            "title": titles.get(entry["id"], ""),
            "score": round(entry["score"], 2),
            "used": entry["id"] in used,
        }
        for entry in record["retrieved"]
    ]
    if not knowledge_items:
        knowledge_items = [
            {"id": source, "title": titles.get(source, ""), "score": None, "used": True}
            for source in record["sources"]
        ]
    delivery = record["delivery"]
    mode = record["mode"]
    origin = _mode_origin(record["mode_from"])
    delivery_text = (
        {
            "sent": "Sent to the visitor",
            "held": "Held for a person to review",
            "failed": "Could not be sent",
        }.get(delivery, "Nothing was sent")
        + (f". Delivery mode: {mode}" + (f", {origin}" if origin else "") if mode else "")
        + "."
    )
    delivery_items = []
    if record["held_because"]:
        delivery_items.append({"label": "Held because", "value": _words(record["held_because"])})
    for failure in record["handoff_failures"]:
        delivery_items.append({"label": "Hand-off step failed", "value": _words(failure)})
    for note in record["notifications"]:
        delivery_items.append({"label": "Notification", "value": _words(note.replace(":", " "))})
    checks = [
        {"label": name, "value": outcome}
        for name, _, outcome in (check.partition(":") for check in record["checks"])
    ]
    return {
        "at": record["at"],
        "decision": _words(record["decision"]),
        "reason": _words(record["reason"]),
        "steps": [
            _step(
                "guard",
                "Guard",
                f"Stopped by the {_words(guard)} guard." if guard else "No guard stopped it.",
                code=True,
                tone="stop" if guard else "pass",
            ),
            _step("triage", "Triage", triage, code=False),
            _step(
                "tier",
                "Tier, in code",
                (
                    f"{_words(tier)}, from the client's table. The model cannot choose it."
                    if model_asked
                    else f"{_words(tier)}, fixed in code. No model decided it."
                )
                if tier
                else "Not reached.",
                code=True,
            ),
            _step("history", "History", _history_text(record), code=False),
            _step(
                "knowledge",
                "Knowledge",
                "Looked at these entries."
                if knowledge_items
                else "No knowledge was looked up for this message.",
                code=False,
                items=knowledge_items,
            ),
            _step(
                "checks",
                "Checks, in code",
                "Checked the reply before it went anywhere."
                if checks
                else "No reply checks ran for this message.",
                code=True,
                items=checks,
            ),
            _step("delivery", "Delivery", delivery_text, code=True, items=delivery_items),
            _step("cost", "Cost", "Not recorded for this message.", code=False),
        ],
    }


def why_view(
    reader: AuditReader | None,
    *,
    channel: str,
    thread_key: str,
    titles: Mapping[str, str],
    limit: int = 5,
) -> dict[str, Any]:
    """The newest ``limit`` messages of one conversation and how each was answered."""
    records = reader() if reader is not None else None
    if records is None:
        return {"kept": False, "messages": []}
    mine = [r for r in records if r["channel"] == channel and r["thread_key"] == thread_key]
    shown = [r for r in mine if r["decision"] not in ("duplicate", "busy")][-limit:]
    return {"kept": True, "messages": [_why_message(r, titles) for r in reversed(shown)]}


@dataclass(frozen=True)
class WeekFigures:
    """The last seven days, as the Overview counts them."""

    messages: int = 0
    answered: int = 0
    held: int = 0
    handed_off: int = 0
    handed_off_reached: int = 0
    by_quick_reply: int = 0


def figures_between(
    records: Iterable[Mapping[str, Any]],
    start: datetime,
    end: datetime | None = None,
    *,
    real_only: bool = False,
) -> WeekFigures:
    """Messages and their outcomes for audit records dated in ``[start, end)`` (naive UTC).

    ``real_only`` leaves out the host's own checks (records whose ``check`` is true).
    """
    messages = answered = held = handed = reached = quick = 0
    for record in records:
        when = _moment(record["at"])
        decision = record["decision"]
        if when is None or when < start or decision in NOT_COUNTED:
            continue
        if real_only and record.get("check"):
            continue
        if end is not None and when >= end:
            continue
        messages += 1
        answered += decision == "answered"
        quick += decision == "answered" and record.get("handler") == QUICK_REPLY
        held += decision == "answer_held"
        if decision == "handed_off":
            handed += 1
            reached += not record["handoff_failures"]
    return WeekFigures(messages, answered, held, handed, reached, quick)


def most_tapped(
    records: Iterable[Mapping[str, Any]], start: datetime, *, limit: int = 5
) -> list[dict[str, Any]]:
    """The buttons tapped most since ``start`` (naive UTC), as ``{button, taps}``, most first.

    Read from the audit records' ``quick_reply:<button id>`` tags: ids and counts, never what a
    visitor wrote. A greeting's welcome menu is not a button, so it is not counted.
    """
    counts: Counter[str] = Counter()
    prefix = f"{QUICK_REPLY}:"
    for record in records:
        when = _moment(record["at"])
        if (
            when is None
            or when < start
            or record.get("check")
            or record.get("handler") != QUICK_REPLY
        ):
            continue
        for tag in record.get("tags") or ():
            if isinstance(tag, str) and tag.startswith(prefix) and tag != f"{prefix}welcome":
                counts[tag.removeprefix(prefix)] += 1
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [{"button": name, "taps": taps} for name, taps in ranked[:limit]]


def _week(records: Iterable[Mapping[str, Any]], since: datetime) -> WeekFigures:
    return figures_between(records, since)


_CHANNEL_LABELS = {
    "web_widget": "Website chat",
    "messenger": "Messenger",
    "instagram": "Instagram",
    "whatsapp": "WhatsApp",
    "email": "Email",
    "zalo": "Zalo",
}


def _channel_label(kind: str, channel_type: str) -> str:
    return _CHANNEL_LABELS.get(kind) or channel_type.removeprefix("Channel::") or "Other channel"


def overview_view(
    reader: AuditReader | None,
    *,
    inboxes: Sequence[tuple[int, str, str]],
    mode_for: Callable[[str, str], ModeChoice],
    kind_of: Callable[[str], str],
    outcomes: Callable[[datetime, datetime], dict[str, int]],
    now: datetime,
    gaps: Callable[[datetime, datetime], dict[str, int | None]] | None = None,
) -> dict[str, Any]:
    """Each inbox with its own delivery mode, and the last seven days' figures.

    ``gaps`` reads the suggested-answer figures of the same days; without it the figures are
    left out of the answer, as a service that keeps no suggestions has none.

    ``inboxes`` are the administrator's inboxes as Chatwoot listed them at
    sign-in, as (id, channel type, name).
    """
    naive = now.astimezone(UTC).replace(tzinfo=None)
    since = naive - timedelta(days=7)
    rows = []
    for inbox_id, channel_type, name in inboxes:
        kind = kind_of(channel_type)
        choice = mode_for(kind, str(inbox_id))
        rows.append(
            {
                "inbox_id": inbox_id,
                "name": name or f"Inbox {inbox_id}",
                "channel": _channel_label(kind, channel_type),
                "kind": kind,
                "mode": choice.mode.value,
                "origin": choice.origin(),
            }
        )
    records = reader() if reader is not None else None
    tapped: list[dict[str, Any]] = []
    reviewed = outcomes(since, naive)
    week: dict[str, Any] = {
        "drafts_sent_as_written": reviewed.get("sent_as_written", 0),
        "drafts_sent_edited": reviewed.get("sent_edited", 0),
    }
    if records is not None:
        week.update(asdict(_week(records, since)))
        tapped = most_tapped(records, since)
    view: dict[str, Any] = {
        "inboxes": rows,
        "audit_kept": records is not None,
        "since": since.replace(tzinfo=UTC).isoformat(),
        "week": week,
        "most_tapped": tapped,
    }
    if gaps is not None:
        view["gaps"] = gaps(since, naive)
    return view


def _provides(source: KnowledgeSource) -> str:
    if source.type == "website":
        return f"Pages listed in the sitemap of {urlsplit(source.url).hostname}"
    if source.type == "google_drive":
        return "Google Docs in a link-shared Drive folder"
    if source.type == "instagram":
        return f"Captions of the latest {source.max_posts} Instagram posts"
    return "Hand-written answers"


def _token_state(expires: str, today: date) -> str:
    try:
        day = date.fromisoformat(expires)
    except ValueError:
        return ""
    if day < today:
        return "expired"
    return "soon" if day - today <= timedelta(days=30) else "ok"


def _status(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("version") == 1 else None


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _says(
    result: str,
    *,
    at: str,
    entries: int | None,
    refused: int | None,
    expires: str,
    expiry_state: str,
) -> str:
    """One sentence about a source, from what the service knows and nothing else.

    A figure the service does not have is left out, never drawn as a dash: a source with no
    sync result and no loaded entries is "Not read yet", and one the service holds entries
    for with no sync result is "Live". The access token's expiry appears only when the
    source has one.
    """
    # The client puts the viewer's own date and time where {when} stands.
    day = "{when}" if at else ""
    expiry = _date(expires)
    counted = _plural(entries, "entry", "entries") if entries is not None else ""
    saved_before = "still answering from the knowledge saved before"
    if result == "live":
        parts = ["Live", counted]
    elif result == "ok":
        parts = [f"Synced {day}".strip(), counted]
    elif result == "gate_refused":
        # The check stops the whole sync: nothing was left out, nothing was saved.
        found = (
            _plural(refused, "possible private detail", "possible private details") + " found"
            if refused
            else "a possible private detail found"
        )
        parts = [
            f"Stopped by the secret check {day}".strip(),
            found,
            "so nothing from this sync was saved",
            saved_before,
        ]
    elif result == "failed":
        parts = [
            f"Could not be read {day}".strip(),
            "nothing from this sync was saved",
            saved_before,
        ]
    elif result == "held_back":
        parts = [
            f"Read {day}".strip(),
            counted,
            "not saved because the secret check stopped another source",
        ]
    else:
        parts = ["Not read yet"]
    if expiry:
        if expiry_state == "expired":
            parts.append(f"access token expired {expiry}")
        else:
            soon = " (soon)" if expiry_state == "soon" else ""
            parts.append(f"access token expires {expiry}{soon}")
    return ", ".join(part for part in parts if part) + "."


def _date(value: str) -> str:
    """A date such as ``2027-03-15`` as ``15 Mar 2027``, or empty when it is not one."""
    try:
        moment = date.fromisoformat(value)
    except ValueError:
        return ""
    return f"{moment.day} {moment:%b %Y}"


def knowledge_view(
    sources: Sequence[KnowledgeSource],
    status_path: Path | None,
    requests: SourceRequests | None,
    *,
    now: datetime,
    operator_alerted: bool = False,
    live_entries: Mapping[str, int] | None = None,
    changed_at: str = "",
) -> dict[str, Any]:
    """Every configured source with its last sync, and the sources requested but not added yet.

    With no readable status file, a source with entries loaded in the running service reads
    ``live`` with that count, and ``changed_at`` says when the knowledge last changed (an ISO
    time the deploy sets, empty when unknown). A kept status file always wins.
    """
    status = _status(status_path)
    if status is not None:
        live_entries = None
    kept: dict[str, Mapping[str, Any]] = {}
    overall = ""
    at = ""
    detail = ""
    expiries: Mapping[str, Any] = {}
    if status is not None:
        overall = _text(status.get("result"))
        at = _text(status.get("at"))
        detail = _text(status.get("detail"))
        raw_sources = status.get("sources")
        for item in raw_sources if isinstance(raw_sources, list) else []:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                kept[item["id"]] = item
        raw_expiry = status.get("token_expires")
        expiries = raw_expiry if isinstance(raw_expiry, dict) else {}
    today = now.astimezone(UTC).date()
    rows = []
    for source in sources:
        item = kept.get(source.id)
        expires = _text(expiries.get(source.id))
        result = "never_synced" if item is None else overall
        loaded = (live_entries or {}).get(source.id)
        if status is None and loaded:
            result = "live"
        if item is not None and overall == "gate_refused" and not _count(item.get("refused")):
            # The gate refuses the whole sync, but only some sources tripped it.
            result = "held_back"
        entries = (
            _count(item.get("entries"))
            if item is not None
            else (loaded if result == "live" else None)
        )
        refused = _count(item.get("refused")) if item is not None else None
        token_state = _token_state(expires, today)
        rows.append(
            {
                "id": source.id,
                "type": source.type,
                "provides": _provides(source),
                "last_sync": at if item is not None else "",
                "result": result,
                "entries": entries,
                "left_out": _count(item.get("left_out")) if item is not None else None,
                "refused": refused,
                "token_expires": expires,
                "token_state": token_state,
                "says": _says(
                    result,
                    at=at if item is not None else "",
                    entries=entries,
                    refused=refused,
                    expires=expires,
                    expiry_state=token_state,
                ),
            }
        )
    return {
        "status_kept": status is not None,
        "result": overall,
        "at": at,
        "detail": detail,
        "sources": rows,
        "requests": requests.pending() if requests is not None else [],
        "can_request": requests is not None,
        "operator_alerted": operator_alerted,
        "changed_at": _changed_at(changed_at),
    }


def _changed_at(value: str) -> str:
    """``value`` as a UTC ISO time, or empty when it is not a time."""
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        return ""
    if moment.tzinfo is None:
        return ""
    return moment.astimezone(UTC).isoformat()


class SourceRequestError(ValueError):
    """A link cannot be recorded. ``status`` is the HTTP status that fits it."""

    def __init__(self, status: int, error: str) -> None:
        super().__init__(error)
        self.status, self.error = status, error


MAX_PENDING_REQUESTS = 50
_FOLDER_MARK = "/drive/folders/"


def _normal(link: str) -> str:
    parts = urlsplit(link)
    return f"{parts.hostname}{parts.path.rstrip('/')}{'?' + parts.query if parts.query else ''}"


def _kind(link: str) -> str:
    parts = urlsplit(link)
    host = parts.hostname or ""
    if host == "drive.google.com" and _FOLDER_MARK in parts.path:
        return "google_drive"
    if host == "docs.google.com" and parts.path.startswith("/spreadsheets/"):
        return "google_sheet"
    return "website"


def _ordinary_host(host: str) -> bool:
    """A name on the public internet, not an address or a name only a network resolves."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return False
    return "." in host and not host.endswith((".local", ".internal", ".localhost", ".lan"))


def _folder_of(link: str) -> str:
    return urlsplit(link).path.split(_FOLDER_MARK, 1)[1].split("/", 1)[0]


class SourceRequests:
    """Links an administrator asked to add, kept as lines of JSON until a person acts on them."""

    def __init__(self, path: Path, *, configured: Sequence[KnowledgeSource] = ()) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._known = {_normal(s.url) for s in configured if s.url} | {
            f"drive:{s.folder_id}" for s in configured if s.folder_id
        }

    def _read(self) -> list[dict[str, Any]]:
        try:
            lines = self._path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        found = []
        for line in lines:
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict) and isinstance(data.get("link"), str):
                found.append(data)
        return found

    def pending(self) -> list[dict[str, Any]]:
        """The requests still waiting, oldest first: id, link, type and when."""
        return [
            {
                "id": _text(r.get("id")),
                "link": r["link"],
                "type": _text(r.get("type")),
                "at": _text(r.get("at")),
            }
            for r in self._read()
            if r.get("state") == "pending"
        ]

    def add(self, link: str, *, by: str, now: datetime) -> dict[str, Any]:
        """Record ``link`` as a request. Raises :class:`SourceRequestError`."""
        link = link.strip()
        if not is_public_url(link):
            raise SourceRequestError(400, "Paste a full https link to a page or a folder")
        parts = urlsplit(link)
        if not _ordinary_host((parts.hostname or "").lower()):
            raise SourceRequestError(400, "That link does not point to a public website")
        link = parts._replace(fragment="").geturl()
        kind = _kind(link)
        key = f"drive:{_folder_of(link)}" if kind == "google_drive" else _normal(link)
        with self._lock:
            waiting = self.pending()
            if key in self._known or key in {
                f"drive:{_folder_of(r['link'])}"
                if r["type"] == "google_drive"
                else _normal(r["link"])
                for r in waiting
            }:
                raise SourceRequestError(409, "That source is already added or requested")
            if len(waiting) >= MAX_PENDING_REQUESTS:
                raise SourceRequestError(409, "Too many requests are waiting to be added")
            request = {
                "id": f"source-request-{len(self._read()) + 1}",
                "link": link,
                "type": kind,
                "at": now.astimezone(UTC).replace(microsecond=0).isoformat(),
                "by": by,
                "state": "pending",
            }
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(request, sort_keys=True) + "\n")
        logger.info("knowledge source request %s from %s", request["id"], by)
        return {k: request[k] for k in ("id", "link", "type", "at")}


_WHO: tuple[tuple[str, str, str, str], ...] = (
    (
        "assistant",
        "The assistant answers",
        "auto_answer",
        "Answered when the model is sure enough.",
    ),
    ("coordinators", "Coordinators answer", "needs_admin", "The assistant does not answer these."),
    ("senior_person", "A senior person answers", "needs_executive", "Always handed to a person."),
    ("nobody", "Nobody answers", "skip", "Left alone: no reply, no hand-off."),
)

_PRICES = {
    "always_hand_off": "Any mention of money goes to a senior person.",
    "published_prices_only": (
        "A question about a usual price is answered from the published prices only. "
        "A price the cited knowledge does not state goes to a senior person."
    ),
    "draft_for_approval": (
        "A question about a usual price is answered, but the reply waits for approval."
    ),
}


def _fixed_replies(config: ClientConfig) -> list[dict[str, Any]]:
    delivery = config.delivery
    found: list[dict[str, Any]] = []
    languages = list(config.triage.languages)
    for kind, label, own, text_of in (
        ("holding", "Holding message, when a person is brought in", delivery.holding, None),
        ("identity", 'Answer to "are you a bot?"', delivery.identity, config.identity_text),
        (
            "still_waiting",
            "Still waiting, after a hand-off nobody answered",
            delivery.still_waiting,
            config.still_waiting_text,
        ),
    ):
        for language in languages:
            text = text_of(language) if text_of is not None else own.get(language)
            if text:
                found.append(
                    {
                        "kind": kind,
                        "label": label,
                        "language": language,
                        "text": text,
                        "built_in": language not in own,
                    }
                )
    for name, texts in sorted(config.templates.items()):
        for language, text in sorted(texts.items()):
            found.append(
                {
                    "kind": "template",
                    "label": f"Fixed answer: {name.replace('_', ' ')}",
                    "language": language,
                    "text": text,
                    "built_in": False,
                }
            )
    return found


def responses_view(config: ClientConfig) -> dict[str, Any]:
    """The client's category table by who answers, and the rest of what visitors are told.

    Read-only: it is built from the configuration alone.
    """
    triage = config.triage
    groups = []
    for who, label, tier, note in _WHO:
        rows = [
            {"name": rule.name, "description": rule.description, "escalates_to": rule.escalates_to}
            for rule in triage.categories
            if (rule.auto_answer and tier == "auto_answer")
            or (not rule.auto_answer and rule.escalates_to == tier)
        ]
        groups.append({"who": who, "label": label, "note": note, "categories": rows})
    voice = config.voice
    styles = [{"language": "", **_style(voice.style)}] + [
        {"language": code, **_style(style)} for code, style in voice.languages.items()
    ]
    disclosure = {
        "on": bool(config.delivery.disclosure),
        "lines": [
            {"language": code, "text": config.with_agent_name(text)}
            for code, text in config.delivery.disclosure.items()
        ],
        "after_hours": config.delivery.disclosure_after_hours,
    }
    return {
        "groups": groups,
        "money": {
            "prices": triage.prices,
            "prices_text": _PRICES[triage.prices],
            "topics": list(triage.published_money_topics),
            "always_senior": (
                "Money a person gave or plans to give, account details, and any other mention "
                "of money go to a senior person."
            ),
        },
        "voice": {"enabled": voice.enabled, "styles": [s for s in styles if s["set"]]},
        "fixed_replies": _fixed_replies(config),
        "disclosure": disclosure,
        "confidence_threshold": triage.confidence_threshold,
        "languages": dict(triage.languages),
    }


def _style(style: Any) -> dict[str, Any]:
    values = {
        name: getattr(style, name) or ""
        for name in ("tone", "formality", "warmth", "emoji", "sign_off")
    }
    return {**values, "set": any(values.values())}


_OUTCOMES = {
    "would_send": "Would be sent to the visitor.",
    "would_hold": "Would be held for a person to review.",
    "would_hand_off": "Would be handed to a person.",
    "would_skip": "Would be left alone: no reply and no hand-off.",
    "would_drop": "Would be dropped before triage.",
}


def trial_view(
    trial: Trial, *, titles: Mapping[str, str], mode_origin_text: str = ""
) -> dict[str, Any]:
    """A trial's steps in the same shape as *why this reply*, plus the drafted reply."""
    guard = trial.guard
    steps = [
        _step(
            "guard",
            "Guard",
            f"Stopped by the {_words(guard)} guard." if guard else "No guard stopped it.",
            code=True,
            tone="stop" if guard else "pass",
        )
    ]
    if guard:
        return _trial_dict(trial, steps, mode_origin_text, titles)
    if trial.quick_reply:
        steps.extend(_quick_steps(trial, titles))
    elif trial.identity_answer:
        steps.append(
            _step(
                "triage",
                "Triage",
                "Recognised in code as a question about whether this is an automated "
                "assistant. No model was asked.",
                code=True,
            )
        )
        steps.append(
            _step("reply", "Fixed reply", "Answered with the client's identity text.", code=True)
        )
    else:
        steps.append(_step("triage", "Triage", _trial_triage(trial), code=False))
        steps.append(
            _step(
                "tier",
                "Tier, in code",
                (
                    f"{_words(trial.tier)}, from the client's table. The model cannot choose it."
                    if trial.model_asked
                    else f"{_words(trial.tier)}, fixed in code. No model decided it."
                ),
                code=True,
            )
        )
        steps.append(
            _step(
                "history",
                "History",
                "A trial reads no earlier messages: a typed message has none.",
                code=False,
            )
        )
        steps.append(
            _step(
                "knowledge",
                "Knowledge",
                "Looked at these entries."
                if trial.knowledge
                else "No knowledge was looked up for this message.",
                code=False,
                items=[
                    {
                        "id": entry.id,
                        "title": titles.get(entry.id, ""),
                        "score": None if entry.score is None else round(entry.score, 2),
                        "used": entry.used,
                    }
                    for entry in trial.knowledge
                ],
            )
        )
        steps.append(
            _step(
                "checks",
                "Checks, in code",
                "Checked the drafted reply."
                if trial.checks
                else "No reply was drafted, so no reply checks ran.",
                code=True,
                items=[
                    {"label": name, "value": outcome}
                    for name, _, outcome in (c.partition(":") for c in trial.checks)
                ],
            )
        )
    delivery_items = []
    if trial.reason:
        delivery_items.append({"label": "Because", "value": _words(trial.reason)})
    if trial.held_because:
        delivery_items.append({"label": "Held because", "value": _words(trial.held_because)})
    steps.append(
        _step(
            "delivery",
            "Delivery",
            f"{_OUTCOMES[trial.outcome]} Delivery mode: {trial.mode}"
            + (f", {mode_origin_text}" if mode_origin_text else "")
            + ". Nothing was sent.",
            code=True,
            items=delivery_items,
        )
    )
    return _trial_dict(trial, steps, mode_origin_text, titles)


def _quick_steps(trial: Trial, titles: Mapping[str, str]) -> list[dict[str, Any]]:
    """The steps of a trial that was a quick reply: matched in code, no model asked."""
    words = (
        "a greeting, so it gets the welcome menu"
        if trial.quick_reply == "welcome"
        else f"the button {trial.quick_reply!r}"
    )
    steps = [
        _step(
            "quick_reply",
            "Quick reply",
            f"Matched in code as {words}. No classifier or model was asked.",
            code=True,
            items=[{"label": "Knowledge entry", "value": trial.quick_entry}]
            if trial.quick_entry
            else [],
        )
    ]
    if trial.quick_entry and titles.get(trial.quick_entry):
        steps[0]["items"][0]["value"] = f"{trial.quick_entry} {titles[trial.quick_entry]}"
    if trial.menu:
        steps.append(
            _step(
                "menu",
                "Menu sent with it",
                "Website chat, Messenger and WhatsApp draw these as buttons; Instagram and Zalo "
                "as numbered lines; email gets no menu.",
                code=True,
                items=[
                    {"label": f"Button {n}", "value": name} for n, name in enumerate(trial.menu, 1)
                ],
            )
        )
    return steps


def _trial_triage(trial: Trial) -> str:
    if trial.classifier == UNAVAILABLE:
        return "The model could not be reached."
    said = f"The model reported {_words(trial.category)}"
    if trial.confidence is not None:
        said += f" at {round(trial.confidence * 100)}%"
    return said + "."


def _unsorted(trial: Trial) -> str:
    """Why a trial has no topic of the model's, in plain words; empty when the model sorted it."""
    if trial.model_asked:
        return ""
    if trial.guard:
        return f"it was stopped by the {_words(trial.guard)} guard before the model was asked"
    if trial.classifier == UNAVAILABLE:
        return "the model could not be reached, so a person gets it"
    if trial.identity_answer:
        return "it asks whether this is an automated assistant, which is answered in code"
    if trial.quick_reply:
        return "it matches a quick reply, which is answered in code"
    return "the model was not asked"


def _trial_dict(
    trial: Trial, steps: list[dict[str, Any]], origin: str, titles: Mapping[str, str]
) -> dict[str, Any]:
    return {
        "outcome": trial.outcome,
        "outcome_text": _OUTCOMES[trial.outcome],
        "mode": trial.mode,
        "origin": origin,
        "steps": steps,
        "reply": trial.reply,
        "disclosure": trial.disclosure,
        "topic": trial.category if trial.model_asked else "",
        "language": trial.language if trial.model_asked else "",
        "tier": trial.tier,
        "unsorted": _unsorted(trial),
        "unsure": trial.unsure,
        "signals": list(trial.signals),
        "knowledge": [
            {"id": entry.id, "title": titles.get(entry.id, ""), "used": entry.used}
            for entry in trial.knowledge
        ],
    }


def identity_view(config: ClientConfig, requests: IdentityRequests | None) -> dict[str, Any]:
    """The assistant's name and icon, and the changes waiting for the operator."""
    agent = config.agent
    shown = agent.name or f"{config.organisation.name} assistant"
    return {
        "name": agent.name,
        "icon": agent.icon,
        "icons": list(AGENT_ICONS),
        "name_max": MAX_AGENT_NAME,
        "in_chatwoot_as": shown,
        "disclosure_example": next(
            (config.with_agent_name(text) for text in config.delivery.disclosure.values()),
            "",
        ),
        "requests": requests.pending() if requests is not None else [],
        "can_request": requests is not None,
    }


MAX_PENDING_IDENTITY_REQUESTS = 5


class IdentityRequests:
    """Name and icon changes an administrator asked for, kept as lines of JSON until applied."""

    def __init__(self, path: Path, *, config: ClientConfig) -> None:
        self._path = path
        self._config = config
        self._lock = threading.Lock()

    def _read(self) -> list[dict[str, Any]]:
        try:
            lines = self._path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        found = []
        for line in lines:
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("state") in ("pending", "applied"):
                found.append(data)
        return found

    def pending(self) -> list[dict[str, Any]]:
        """The requests still waiting, oldest first."""
        return [
            {
                "id": _text(r.get("id")),
                "name": r["name"] if isinstance(r.get("name"), str) else None,
                "icon": r["icon"] if isinstance(r.get("icon"), str) else None,
                "at": _text(r.get("at")),
            }
            for r in self._read()
            if r.get("state") == "pending"
        ]

    def add(self, name: str | None, icon: str | None, *, by: str, now: datetime) -> dict[str, Any]:
        """Record a change. Raises :class:`SourceRequestError`, whose status fits the problem."""
        name = name.strip() if name is not None else None
        problems = list(agent_problems(name, icon, "agent"))
        if problems:
            raise SourceRequestError(400, problems[0])
        current = self._config.agent
        name = None if name == current.name else name
        icon = None if icon == current.icon else icon
        if name is None and icon is None:
            raise SourceRequestError(400, "Choose a new name or a new icon")
        with self._lock:
            waiting = self.pending()
            if any(r["name"] == name and r["icon"] == icon for r in waiting):
                raise SourceRequestError(409, "That change is already waiting for review")
            if len(waiting) >= MAX_PENDING_IDENTITY_REQUESTS:
                raise SourceRequestError(409, "Too many changes are waiting for review")
            request = {
                "id": f"identity-request-{len(self._read()) + 1}",
                "name": name,
                "icon": icon,
                "at": now.astimezone(UTC).replace(microsecond=0).isoformat(),
                "by": by,
                "state": "pending",
            }
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(request, sort_keys=True) + "\n")
        logger.info("identity change request %s from %s", request["id"], by)
        return {k: request[k] for k in ("id", "name", "icon", "at")}
