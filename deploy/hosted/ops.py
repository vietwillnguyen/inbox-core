#!/usr/bin/env python3
"""The multi-client host's alert and report helpers (docs/hosted.md#alerts-and-reports).

inbox-core-host calls this for everything that is a decision about numbers or
a message to a webhook; the standard library only, so the server needs nothing
installed. Every message is built from fixed phrases, names and numbers: never
text from a conversation, a model's error or a client's file.

  ops.py post TEXT                 post TEXT to the webhook in $OPS_WEBHOOK_URL (never
                                   an argument: other processes can read those)
  ops.py spend-due STATE DAY CAP SPENT
                                   the percentages (50, 80) that SPENT has newly reached of
                                   the daily CAP on DAY, one a line; STATE remembers a day's
  ops.py spend-mark STATE DAY PERCENT
  ops.py spend-text NAME PERCENT CAP SPENT
  ops.py summary-text NAME LABEL COST < counts.json
                                   the daily summary or monthly report line; LABEL is such
                                   as "summary for 2026-12-21"; COST is a number or "unknown"
  ops.py watch-due STATE KIND PERCENT
                                   "alert" once PERCENT passes 80, "recovered" once after
  ops.py watch-mark STATE KIND alert|recovered
  ops.py watch-text HOST KIND PERCENT alert|recovered
  ops.py outcome-text HOST NAME OUTCOME DETAIL
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

THRESHOLDS = (50, 80)
LIMIT_PERCENT = 80
ATTEMPTS = 3
RETRY_SECONDS = 5
KINDS = ("memory", "disk")


def webhook_allowed(url: str) -> bool:
    """A Discord webhook or other https endpoint, or plain http on loopback (the tests)."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "https" and parts.hostname:
        return True
    return parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost")


def post(url: str, text: str, *, sleep: float = RETRY_SECONDS) -> bool:
    """Send ``text`` to ``url``, up to three tries; True once one is accepted.

    No @mention in a message ever pings anyone, and the URL is never printed.
    """
    if not webhook_allowed(url):
        print("ops: the webhook is not an https address", file=sys.stderr)
        return False
    body = json.dumps({"content": text[:1900], "allowed_mentions": {"parse": []}}).encode()
    for attempt in range(1, ATTEMPTS + 1):
        request = urllib.request.Request(  # noqa: S310 - scheme checked above
            url,
            data=body,
            headers={"Content-Type": "application/json", "User-Agent": "inbox-core-host/1"},
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as reply:  # noqa: S310
                if 200 <= reply.status < 300:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        if attempt < ATTEMPTS:
            time.sleep(sleep * attempt)
    print(f"ops: could not post after {ATTEMPTS} attempts", file=sys.stderr)
    return False


def _load(state: Path) -> dict[str, object]:
    try:
        data = json.loads(state.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(state: Path, data: dict[str, object]) -> None:
    state.parent.mkdir(parents=True, exist_ok=True)
    partial = state.with_name(state.name + ".new")
    partial.write_text(json.dumps(data, sort_keys=True))
    os.replace(partial, state)


def spend_due(state: Path, day: str, cap: float, spent: float) -> list[int]:
    """Thresholds ``spent`` has reached of ``cap`` that have not been sent for ``day``."""
    if cap <= 0:
        return []
    sent = _load(state)
    done = (
        sent.get("sent", [])
        if sent.get("day") == day and isinstance(sent.get("sent"), list)
        else []
    )
    percent = spent / cap * 100
    return [t for t in THRESHOLDS if percent >= t and t not in done]


def spend_mark(state: Path, day: str, percent: int) -> None:
    """Remember that the alert for ``percent`` went out on ``day``."""
    data = _load(state)
    done = (
        data.get("sent", [])
        if data.get("day") == day and isinstance(data.get("sent"), list)
        else []
    )
    _save(state, {"day": day, "sent": sorted({*done, percent})})


def spend_text(name: str, percent: int, cap: float, spent: float) -> str:
    """The spend alert for ``name``."""
    return (
        f"inbox-core {name}: model spend has reached {percent} percent of the daily cap "
        f"({spent:.2f} of {cap:.2f} US dollars)"
    )


def summary_text(name: str, label: str, counts: dict[str, object], cost: str) -> str:
    """The daily summary or monthly report line from the report command's numbers."""
    cost_text = (
        f"{float(cost):.2f} US dollars" if cost.replace(".", "", 1).isdigit() else "not available"
    )
    return (
        f"inbox-core {name}: {label}: {int(counts['messages'])} messages, "  # type: ignore[call-overload]
        f"{int(counts['answered'])} answered, {int(counts['held'])} held, "  # type: ignore[call-overload]
        f"{int(counts['handed_off'])} handed off, "  # type: ignore[call-overload]
        f"{int(counts['drafts_sent_as_written'])} drafts sent as written, cost {cost_text}"  # type: ignore[call-overload]
    )


def watch_due(state: Path, kind: str, percent: int) -> str:
    """``alert`` when ``kind`` passes the limit, ``recovered`` once it falls back, else nothing."""
    alerting = _load(state).get(kind) is True
    if percent > LIMIT_PERCENT and not alerting:
        return "alert"
    if percent <= LIMIT_PERCENT and alerting:
        return "recovered"
    return ""


def watch_mark(state: Path, kind: str, change: str) -> None:
    """Remember that ``kind`` is alerting (``alert``) or is not (``recovered``)."""
    data = _load(state)
    data[kind] = change == "alert"
    _save(state, data)


def watch_text(host: str, kind: str, percent: int, change: str) -> str:
    """The host memory or disk alert."""
    if change == "recovered":
        return f"inbox-core hosted {host}: {kind} is back to {percent} percent"
    return (
        f"inbox-core hosted {host}: {kind} is at {percent} percent, "
        f"above the {LIMIT_PERCENT} percent limit"
    )


def outcome_text(host: str, name: str, outcome: str, detail: str) -> str:
    """One client's deploy, backup, restore or check outcome for VN Labs."""
    return f"inbox-core hosted {host}: client {name}: {outcome}. {detail}"


def main(argv: list[str] | None = None) -> int:
    """Run one command; see the module's docstring."""
    args = sys.argv[1:] if argv is None else argv
    command, rest = (args[0], args[1:]) if args else ("", [])
    try:
        if command == "post" and len(rest) == 1:
            return 0 if post(os.environ.get("OPS_WEBHOOK_URL", ""), rest[0]) else 1
        if command == "spend-due" and len(rest) == 4:
            for percent in spend_due(Path(rest[0]), rest[1], float(rest[2]), float(rest[3])):
                print(percent)
            return 0
        if command == "spend-mark" and len(rest) == 3:
            spend_mark(Path(rest[0]), rest[1], int(rest[2]))
            return 0
        if command == "spend-text" and len(rest) == 4:
            print(spend_text(rest[0], int(rest[1]), float(rest[2]), float(rest[3])))
            return 0
        if command == "summary-text" and len(rest) == 3:
            print(summary_text(rest[0], rest[1], json.load(sys.stdin), rest[2]))
            return 0
        if command == "watch-due" and len(rest) == 3 and rest[1] in KINDS:
            print(watch_due(Path(rest[0]), rest[1], int(rest[2])))
            return 0
        if command == "watch-mark" and len(rest) == 3 and rest[1] in KINDS:
            watch_mark(Path(rest[0]), rest[1], rest[2])
            return 0
        if command == "watch-text" and len(rest) == 4 and rest[1] in KINDS:
            print(watch_text(rest[0], rest[1], int(rest[2]), rest[3]))
            return 0
        if command == "outcome-text" and len(rest) == 4:
            print(outcome_text(*rest))
            return 0
    except (ValueError, KeyError, TypeError) as error:
        print(f"ops: {type(error).__name__}", file=sys.stderr)
        return 2
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
