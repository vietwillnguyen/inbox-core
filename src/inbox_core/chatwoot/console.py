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
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from inbox_core.config import KnowledgeSource
from inbox_core.delivery import ModeChoice, mode_origin
from inbox_core.knowledge import is_public_url
from inbox_core.pipeline import HISTORY_UNAVAILABLE, IDENTITY, UNAVAILABLE

__all__ = [
    "ADMIN_ROLE",
    "AuditReader",
    "SourceRequestError",
    "SourceRequests",
    "jsonl_audit_reader",
    "knowledge_view",
    "memory_audit_reader",
    "overview_view",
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


def _week(records: Iterable[Mapping[str, Any]], since: datetime) -> WeekFigures:
    messages = answered = held = handed = reached = 0
    for record in records:
        when = _moment(record["at"])
        decision = record["decision"]
        if when is None or when < since or decision in NOT_COUNTED:
            continue
        messages += 1
        answered += decision == "answered"
        held += decision == "answer_held"
        if decision == "handed_off":
            handed += 1
            reached += not record["handoff_failures"]
    return WeekFigures(messages, answered, held, handed, reached)


_CHANNEL_LABELS = {
    "web_widget": "Website chat",
    "messenger": "Messenger",
    "instagram": "Instagram",
    "email": "Email",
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
) -> dict[str, Any]:
    """Each inbox with its own delivery mode, and the last seven days' figures.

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
                "mode": choice.mode.value,
                "origin": choice.origin(),
            }
        )
    records = reader() if reader is not None else None
    reviewed = outcomes(since, naive)
    week: dict[str, Any] = {
        "drafts_sent_as_written": reviewed.get("sent_as_written", 0),
        "drafts_sent_edited": reviewed.get("sent_edited", 0),
    }
    if records is not None:
        week.update(asdict(_week(records, since)))
    return {
        "inboxes": rows,
        "audit_kept": records is not None,
        "since": since.replace(tzinfo=UTC).isoformat(),
        "week": week,
    }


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


def knowledge_view(
    sources: Sequence[KnowledgeSource],
    status_path: Path | None,
    requests: SourceRequests | None,
    *,
    now: datetime,
    operator_alerted: bool = False,
) -> dict[str, Any]:
    """Every configured source with its last sync, and the sources requested but not added yet."""
    status = _status(status_path)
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
        if item is not None and overall == "gate_refused" and not _count(item.get("refused")):
            # The gate refuses the whole sync, but only some sources tripped it.
            result = "held_back"
        rows.append(
            {
                "id": source.id,
                "type": source.type,
                "provides": _provides(source),
                "last_sync": at if item is not None else "",
                "result": result,
                "entries": _count(item.get("entries")) if item is not None else None,
                "left_out": _count(item.get("left_out")) if item is not None else None,
                "refused": _count(item.get("refused")) if item is not None else None,
                "token_expires": expires,
                "token_state": _token_state(expires, today),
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
    }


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
