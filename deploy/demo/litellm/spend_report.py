"""The gateway's spend and usage, from its own records: a report, alerts and a daily summary.

The gateway keeps one row per model call in its database (config.yaml): the
route that answered, tokens, cost, latency, status, whether it fell back to the
next route, and the tags inbox-core sends (client, kind of channel, Chatwoot
inbox, purpose). This file reads them, and the daily cap's count in Redis
(spend_cap.py). It runs in the gateway's image, which has psycopg and redis:

  python spend_report.py ensure   keep the records metadata only (below), now
  python spend_report.py show     the report: the window's spend against
                                  DEMO_DAILY_BUDGET_USD, then calls, failures
                                  and cost by route, channel and purpose, today
                                  and over the last 7 days (UTC), and fallbacks
  python spend_report.py watch    every minute: ensure; with SPEND_SNAPSHOT, write the
                                  figures for the inbox-core console there (names,
                                  counts and cost only); alert DEMO_ALERT_URL once
                                  a window at 50% and at 80% of the budget; and
                                  once a UTC day, a summary of the day before
  python spend_report.py show CLIENT      the same report for one client of the
                                  multi-client host (deploy/hosted): its own
                                  window (spend_cap.py counts each client apart)
  python spend_report.py monthly [YYYY-MM]  every client's calls, failures and
                                  cost in a UTC month (this one by default)

On the multi-client host SPEND_CLIENTS (a JSON list of name, organisation,
budget and alert_url) makes ``watch`` do all of it once per client, each to its
own alert URL, and once a month send each client the month before's cost. A
call's client is its ``client:`` tag, which the gateway sets from the key
(spend_cap.py), so a caller cannot move its cost to another client.

Metadata only, never text: LiteLLM keeps no prompt or reply with
store_prompts_in_spend_logs off, but a provider's error can echo the request,
and LiteLLM stores the error's text with the row. So ``ensure`` gives the table
a trigger that empties the prompt, reply and request columns and drops the
error's text and traceback from every row written, keeping its class and HTTP
status, and scrubs any row written before the trigger was there. demo.sh runs
it before inbox-core starts; ``watch`` checks the trigger every minute.

Alerts and the summary are fixed phrases with numbers, route names and the
tags' fixed words: never anything a visitor wrote. Like the deploy agent's,
they go to a Discord webhook (https://discord.com/api/webhooks/<id>/<token>, or
Apprise's discord://<id>/<token>); any other DEMO_ALERT_URL turns them off with
one line in the log. Each is claimed in Redis before it is sent, so a restart
does not repeat it, and given back when the send fails, to be tried again
later. Best effort: a failure is logged and changes nothing else.

Everything here except the database and Redis calls uses Python's standard
library only, so it is tested without either (tests/demo/test_spend_report.py),
and against the real gateway in deploy/tests/spend_records_test.sh.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

# The daily cap's count and its window (spend_cap.py's KEY), and what this
# file keeps beside it.
KEY = "inbox-core:spend:1d"
ALERTED = KEY + ":alerted:"
SUMMARY = "inbox-core:spend:summary:"
SUMMARY_SINCE = "inbox-core:spend:summary:since"
MONTHLY = "inbox-core:spend:monthly:"
CLIENT_NAME = re.compile(r"[a-z][a-z0-9-]{1,30}")


def window_key(client: str) -> str:
    """The Redis key of a client's window, as spend_cap.py's ``key_for`` counts it."""
    return f"{KEY}:{client}" if client else KEY


def scoped(prefix: str, client: str) -> str:
    """``prefix`` for a client's own claims; the single-client stack keeps the bare prefix."""
    return f"{prefix}{client}:" if client else prefix


SUMMARY_KEEP_SECONDS = 8 * 24 * 60 * 60

THRESHOLDS = (50, 80)
"""Percent of the daily budget at which the watch alerts, once a window each."""

DAYS = 7
"""The report's longer period: today and the six UTC days before it."""

CHANNELS = ("web_widget", "messenger", "instagram", "whatsapp", "email", "zalo")
PURPOSES = ("triage", "answer", "judge", "suggestion", "draft")
ROUTE_PREFIX = "assistant-"
_PLAIN = re.compile(r"[A-Za-z0-9._:/-]{1,60}")

TRIGGER = "inbox_core_metadata_only"
TABLE = '"LiteLLM_SpendLogs"'
# The prompt, the reply and the request are emptied; the error keeps its class
# and status, never its text.
FUNCTION_SQL = f"""
CREATE OR REPLACE FUNCTION {TRIGGER}() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
  NEW.messages := '{{}}'::jsonb;
  NEW.response := '{{}}'::jsonb;
  NEW.proxy_server_request := '{{}}'::jsonb;
  IF jsonb_typeof(NEW.metadata) = 'object' THEN
    NEW.metadata := NEW.metadata
      #- '{{error_information,error_message}}' #- '{{error_information,traceback}}'
      #- '{{proxy_server_request}}' #- '{{spend_logs_metadata}}';
  END IF;
  RETURN NEW;
END
$fn$
"""
TRIGGER_SQL = (
    f"CREATE TRIGGER {TRIGGER} BEFORE INSERT OR UPDATE ON {TABLE} "
    f"FOR EACH ROW EXECUTE FUNCTION {TRIGGER}()"
)
# Rows written before the trigger: the update runs it on each.
SCRUB_SQL = """
UPDATE "LiteLLM_SpendLogs" SET metadata = metadata
WHERE metadata->'error_information' ?| array['error_message', 'traceback']
   OR metadata ?| array['proxy_server_request', 'spend_logs_metadata']
   OR messages::text <> '{}' OR response::text <> '{}' OR proxy_server_request::text <> '{}'
"""
ROWS_SQL = """
SELECT "startTime", COALESCE(model_id, ''), COALESCE(status, ''), COALESCE(spend, 0),
       COALESCE(request_tags::text, '[]'), COALESCE(metadata->>'attempted_fallbacks', '0')
FROM "LiteLLM_SpendLogs" WHERE "startTime" >= %s AND "startTime" < %s
"""


# --- what a row says -----------------------------------------------------------


@dataclass(frozen=True)
class Call:
    """One model call as the gateway recorded it: numbers and fixed words only."""

    started: datetime
    route: str
    client: str
    channel: str
    purpose: str
    cost: float
    failed: bool
    fallback: bool


def route_name(model_id: str) -> str:
    """The route a row names: gemini, openrouter or stand-in for routes.py's.

    A model added in the dashboard is named by its id; a call refused before
    any route (the daily cap) is ``none``.
    """
    if not model_id:
        return "none"
    hosted = re.search(r"--g\d{4}-[0-9a-f]{12}-(.+)$", model_id)
    name = hosted[1] if hosted else model_id.removeprefix(ROUTE_PREFIX)
    return name if _PLAIN.fullmatch(name) else "other"


def _tag(tags: Iterable[object], prefix: str, allowed: Sequence[str]) -> str:
    for tag in tags:
        if isinstance(tag, str) and tag.startswith(prefix):
            value = tag[len(prefix) :]
            return value if value in allowed else "other"
    return "untagged"


def _client_tag(tags: Iterable[object]) -> str:
    for tag in tags:
        if isinstance(tag, str) and tag.startswith("client:"):
            value = tag[len("client:") :]
            return value if CLIENT_NAME.fullmatch(value) else "other"
    return "untagged"


def call_from_row(row: Sequence[Any]) -> Call:
    """A :class:`Call` from one ROWS_SQL row; anything unexpected reads as ``other``."""
    started, model_id, status, spend, tags_text, fallbacks = row
    try:
        tags = json.loads(tags_text)
    except (TypeError, ValueError):
        tags = []
    if not isinstance(tags, list):
        tags = []
    try:
        fallback = int(fallbacks or 0) > 0
    except (TypeError, ValueError):
        fallback = False
    if started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    return Call(
        started=started.astimezone(UTC),
        route=route_name(str(model_id)),
        client=_client_tag(tags),
        channel=_tag(tags, "channel:", CHANNELS),
        purpose=_tag(tags, "purpose:", PURPOSES),
        cost=float(spend or 0),
        failed=status == "failure",
        fallback=fallback and status != "failure",
    )


@dataclass
class Tally:
    """Calls, failed calls, fallbacks and cost, added up."""

    calls: int = 0
    failed: int = 0
    fallbacks: int = 0
    cost: float = 0.0

    def add(self, call: Call) -> None:
        """Count one call."""
        self.calls += 1
        self.failed += call.failed
        self.fallbacks += call.fallback
        self.cost += call.cost


def tally(calls: Iterable[Call]) -> Tally:
    """Every call added up."""
    total = Tally()
    for call in calls:
        total.add(call)
    return total


def grouped(calls: Iterable[Call], key: Callable[[Call], str]) -> dict[str, Tally]:
    """The calls added up by ``key``, most calls first, then by name."""
    groups: dict[str, Tally] = {}
    for call in calls:
        groups.setdefault(key(call), Tally()).add(call)
    return dict(sorted(groups.items(), key=lambda item: (-item[1].calls, item[0])))


GROUPS: tuple[tuple[str, Callable[[Call], str]], ...] = (
    ("route", lambda call: call.route),
    ("channel", lambda call: call.channel),
    ("purpose", lambda call: call.purpose),
)


@dataclass(frozen=True)
class Window:
    """The daily cap's current window: what it has spent and when it renews."""

    spent: float
    budget: float
    renews: datetime | None = None

    @property
    def percent(self) -> float:
        """Spent as a percentage of the budget."""
        return 100 * self.spent / self.budget if self.budget > 0 else 0.0


def day_start(now: datetime) -> datetime:
    """Midnight UTC of ``now``'s day."""
    return datetime(now.year, now.month, now.day, tzinfo=UTC)


def _money(value: float) -> str:
    return f"{value:.6f}"


def _when(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def window_line(window: Window) -> str:
    """One line: the window's spend against the budget, and when it renews."""
    if window.renews is None:
        return (
            f"Nothing spent in the current window: the budget is {window.budget:.2f} "
            "US dollars a day, and the next call that costs anything starts a 24-hour window."
        )
    return (
        f"{window.spent:.4f} of {window.budget:.2f} US dollars spent ({window.percent:.0f}%) "
        f"in the current window, which renews {_when(window.renews)}."
    )


# --- the report ------------------------------------------------------------------


def report(calls: Sequence[Call], window: Window, now: datetime) -> str:
    """What ``show`` prints: the window, then today and the last 7 days side by side."""
    today_start = day_start(now)
    today = [call for call in calls if call.started >= today_start]
    week = list(calls)
    lines = [
        "Model spend",
        f"  {window_line(window)}",
        f"  Fallbacks to the next route: {tally(today).fallbacks} today, "
        f"{tally(week).fallbacks} in the last {DAYS} days.",
        "",
        f"{'':24}{'today (UTC)':>28}   {f'last {DAYS} days':>28}",
        f"{'':24}{'calls':>8}{'failed':>8}{'cost':>12}   {'calls':>8}{'failed':>8}{'cost':>12}",
    ]

    def row(name: str, day: Tally, seven: Tally) -> str:
        return (
            f"{name:24}{day.calls:>8}{day.failed:>8}{_money(day.cost):>12}   "
            f"{seven.calls:>8}{seven.failed:>8}{_money(seven.cost):>12}"
        )

    lines.append(row("all", tally(today), tally(week)))
    for label, key in GROUPS:
        by_day, by_week = grouped(today, key), grouped(week, key)
        for name, seven in by_week.items():
            lines.append(row(f"{label} {name}", by_day.get(name, Tally()), seven))
    if not week:
        lines.append(f"No model calls in the last {DAYS} days.")
    return "\n".join(lines) + "\n"


# --- the snapshot the console reads ---------------------------------------------


def _tally_json(group: Tally) -> dict[str, float | int]:
    return {
        "calls": group.calls,
        "failed": group.failed,
        "fallbacks": group.fallbacks,
        "cost": round(group.cost, 6),
    }


def snapshot(calls: Sequence[Call], window: Window, now: datetime) -> dict[str, Any]:
    """The report as data for the inbox-core console: names, counts and cost, nothing else.

    ``answering`` is the route of the newest call that did not fail: the one
    that last answered a visitor, whichever route the order names first.
    """
    today = [call for call in calls if call.started >= day_start(now)]
    answered = [call for call in calls if not call.failed]
    newest = max(answered, key=lambda call: call.started).route if answered else ""
    return {
        "version": 1,
        "at": now.astimezone(UTC).isoformat(),
        "budget": window.budget,
        "spent": window.spent,
        "renews": window.renews.astimezone(UTC).isoformat() if window.renews else "",
        "answering": newest,
        "today": {"calls": len(today), "cost": round(tally(today).cost, 6)},
        "fallbacks_week": tally(calls).fallbacks,
        "week": {
            label: {name: _tally_json(group) for name, group in grouped(calls, key).items()}
            for label, key in GROUPS
        },
    }


def write_snapshot(path: str, data: Mapping[str, Any]) -> None:
    """Write ``data`` whole or not at all, so the console never reads half a file."""
    temporary = f"{path}.new"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(data, handle, sort_keys=True)
    os.replace(temporary, path)


# --- alerts and the summary -----------------------------------------------------


def due_thresholds(window: Window) -> list[int]:
    """The thresholds the window's spend has reached, lowest first."""
    if window.renews is None or window.budget <= 0:
        return []
    return [percent for percent in THRESHOLDS if window.percent >= percent]


def _organisation(name: str) -> str:
    plain = " ".join(name.split())[:100]
    return plain or "inbox-core"


def threshold_message(organisation: str, percent: int, window: Window) -> str:
    """The alert for reaching ``percent`` of the budget: fixed phrases and numbers."""
    return (
        f"{_organisation(organisation)}: {percent}% of the daily model budget is spent\n"
        f"{window_line(window)} At 100% every message gets the holding message and goes to "
        "a person until the window renews. See: inbox-core-deploy spend (or demo.sh spend)"
    )


def _breakdown(calls: Sequence[Call], key: Callable[[Call], str]) -> str:
    return ", ".join(
        f"{name} {total.calls} ({_money(total.cost)})"
        for name, total in grouped(calls, key).items()
    )


def summary_message(organisation: str, day: date, calls: Sequence[Call], window: Window) -> str:
    """The daily summary of ``day`` (UTC): fixed phrases, numbers and the tags' words."""
    total = tally(calls)
    lines = [
        f"{_organisation(organisation)}: model spend on {day.isoformat()} (UTC)",
        f"Calls {total.calls} ({total.failed} failed, {total.fallbacks} fell back to the next "
        f"route), cost {_money(total.cost)} US dollars.",
    ]
    if calls:
        for label, key in GROUPS:
            lines.append(f"By {label}: {_breakdown(calls, key)}.")
    lines.append(f"Now: {window_line(window)}")
    return "\n".join(lines)


def monthly_message(organisation: str, first: date, calls: Sequence[Call]) -> str:
    """The cost of the month starting ``first`` (UTC): fixed phrases and numbers."""
    total = tally(calls)
    return (
        f"{_organisation(organisation)}: model cost in {first.strftime('%Y-%m')} (UTC)\n"
        f"Calls {total.calls} ({total.failed} failed, {total.fallbacks} fell back to the next "
        f"route), cost {_money(total.cost)} US dollars."
    )


def monthly_report(calls: Sequence[Call], first: date) -> str:
    """What ``monthly`` prints: each client's calls, failures, fallbacks and cost in the month."""
    lines = [
        f"Model cost by client, {first.strftime('%Y-%m')} (UTC)",
        f"{'client':24}{'calls':>8}{'failed':>8}{'fallbacks':>11}{'cost':>12}",
    ]
    by_client = grouped(calls, lambda call: call.client)
    for name, total in sorted(by_client.items()):
        lines.append(
            f"{name:24}{total.calls:>8}{total.failed:>8}{total.fallbacks:>11}{_money(total.cost):>12}"
        )
    everything = tally(calls)
    lines.append(
        f"{'all':24}{everything.calls:>8}{everything.failed:>8}"
        f"{everything.fallbacks:>11}{_money(everything.cost):>12}"
    )
    if not calls:
        lines.append("No model calls in the month.")
    return "\n".join(lines) + "\n"


_DISCORD = re.compile(
    r"https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/webhooks/[0-9]+/[A-Za-z0-9_-]+"
)
_APPRISE_DISCORD = re.compile(r"discord://([0-9]+)/([A-Za-z0-9_-]+)/?")


def discord_webhook(url: str) -> str | None:
    """The Discord webhook to post to, from DEMO_ALERT_URL; None when it is not one."""
    url = url.strip()
    if _DISCORD.fullmatch(url):
        return url
    found = _APPRISE_DISCORD.fullmatch(url)
    if found:
        return f"https://discord.com/api/webhooks/{found[1]}/{found[2]}"
    return None


def discord_body(text: str) -> bytes:
    """The webhook's JSON: the text, cut to Discord's limit, and no mention pings anyone."""
    return json.dumps({"content": text[:1900], "allowed_mentions": {"parse": []}}).encode()


def post(webhook: str, text: str, *, timeout: float = 15) -> None:
    """Send ``text`` to the webhook; raises on any failure. The URL is never logged."""
    request = urllib.request.Request(  # noqa: S310 - an https URL checked above
        webhook,
        data=discord_body(text),
        headers={"Content-Type": "application/json", "User-Agent": "inbox-core-spend"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        response.read()


# --- the watch -------------------------------------------------------------------


class Store:
    """What the watch keeps in Redis: the window, and the claims on each alert."""

    def window(self, budget: float) -> Window:
        """The cap's current window."""
        raise NotImplementedError

    def claim(self, key: str, *, value: str = "1", ms: int | None) -> bool:
        """Take ``key`` for ``ms`` milliseconds, or for good with None; False when taken."""
        raise NotImplementedError

    def release(self, key: str) -> None:
        """Give ``key`` back."""
        raise NotImplementedError

    def get(self, key: str) -> str | None:
        """``key``'s value, or None."""
        raise NotImplementedError


@dataclass
class Watch:
    """One pass of the watch, every minute: the threshold alerts and the daily summary.

    ``send`` raises when it cannot send; the claim is then given back and
    nothing more is tried until ``backoff`` has passed (doubling up to an hour).
    """

    store: Store
    budget: float
    organisation: str
    send: Callable[[str], None]
    calls_on: Callable[[date], list[Call]]
    client: str = ""
    month_calls: Callable[[date, date], list[Call]] | None = None
    log: Callable[[str], None] = print
    failures: int = 0
    resume_at: float = 0.0
    sent: list[str] = field(default_factory=list)

    def _try(self, keys: Sequence[str], text: str, what: str, monotonic: float) -> None:
        try:
            self.send(text)
        except Exception as exc:
            for key in keys:
                self.store.release(key)
            self.failures += 1
            wait = min(60 * 2 ** (self.failures - 1), 3600)
            self.resume_at = monotonic + wait
            self.log(f"could not send the {what} ({type(exc).__name__}); trying again in {wait}s")
            return
        self.failures = 0
        self.sent.append(what)
        self.log(f"sent the {what}")

    def step(self, now: datetime, monotonic: float) -> None:
        """Alert a threshold reached in this window, then the summary of the day before."""
        if monotonic < self.resume_at:
            return
        window = self.store.window(self.budget)
        due = due_thresholds(window)
        if due and window.renews is not None:
            ms = int((window.renews - now).total_seconds() * 1000)
            if ms > 0:
                alerted = scoped(ALERTED, self.client)
                claimed = [p for p in due if self.store.claim(f"{alerted}{p}", ms=ms)]
                if claimed:
                    top = max(claimed)
                    self._try(
                        [f"{alerted}{p}" for p in claimed],
                        threshold_message(self.organisation, top, window),
                        f"{top}% alert",
                        monotonic,
                    )
                    if monotonic < self.resume_at:
                        return
        today = now.astimezone(UTC).date()
        # The day the first watch on a stack runs is partial: the summaries start the day after.
        since_key = scoped(SUMMARY_SINCE, self.client)
        self.store.claim(since_key, value=today.isoformat(), ms=None)
        since = self.store.get(since_key) or today.isoformat()
        self._monthly(today, since, window, monotonic)
        if monotonic < self.resume_at:
            return
        day = today - timedelta(days=1)
        if day.isoformat() <= since:
            return
        key = f"{scoped(SUMMARY, self.client)}{day.isoformat()}"
        if not self.store.claim(key, ms=SUMMARY_KEEP_SECONDS * 1000):
            return
        try:
            calls = self.calls_on(day)
        except Exception as exc:
            self.store.release(key)
            self.log(f"could not read the records for the summary ({type(exc).__name__})")
            return
        self._try(
            [key],
            summary_message(self.organisation, day, calls, window),
            "daily summary",
            monotonic,
        )

    # --- the database and Redis (in the gateway's image only) ----------------------

    def _monthly(self, today: date, since: str, window: Window, monotonic: float) -> None:
        """On the first UTC day of a month, send the month before's cost, once."""
        if self.month_calls is None:
            return
        last = today.replace(day=1) - timedelta(days=1)
        first = last.replace(day=1)
        if first.isoformat() < since[:7] + "-01":
            return
        key = f"{scoped(MONTHLY, self.client)}{first.strftime('%Y-%m')}"
        if not self.store.claim(key, ms=SUMMARY_KEEP_SECONDS * 1000 * 5):
            return
        try:
            calls = self.month_calls(first, today.replace(day=1))
        except Exception as exc:
            self.store.release(key)
            self.log(f"could not read the records for the monthly cost ({type(exc).__name__})")
            return
        self._try(
            [key], monthly_message(self.organisation, first, calls), "monthly cost", monotonic
        )


def _connect() -> Any:
    import psycopg

    return psycopg.connect(
        os.environ["DATABASE_URL"],
        connect_timeout=5,
        options="-c statement_timeout=30000",
        autocommit=True,
    )


def _table_exists(cursor: Any) -> bool:
    cursor.execute("SELECT to_regclass(%s)", (TABLE,))
    return cursor.fetchone()[0] is not None


def _trigger_exists(cursor: Any) -> bool:
    cursor.execute(
        "SELECT 1 FROM pg_trigger WHERE tgname = %s AND tgrelid = to_regclass(%s)",
        (TRIGGER, TABLE),
    )
    return cursor.fetchone() is not None


DEADLOCK = "40P01"
ENSURE_ATTEMPTS = 5


def ensure(*, scrub: bool = True) -> str:
    """Give the records table its trigger (and scrub older rows); what was done, in words.

    Raises LookupError while the gateway has not made the table yet. The gateway builds
    indexes on that table as it starts, and Postgres picks one side of a deadlock with
    them; the choice rolls this transaction back whole, so asking again is safe.
    """
    for attempt in range(1, ENSURE_ATTEMPTS + 1):
        try:
            return _ensure_once(scrub=scrub)
        except Exception as exc:  # psycopg is imported only inside the gateway
            if getattr(exc, "sqlstate", None) != DEADLOCK or attempt == ENSURE_ATTEMPTS:
                raise
            time.sleep(attempt)
    raise AssertionError("unreachable")


def _ensure_once(*, scrub: bool) -> str:
    with _connect() as connection, connection.cursor() as cursor:
        if not _table_exists(cursor):
            raise LookupError("the gateway has not created its records table yet")
        made = False
        if not _trigger_exists(cursor):
            cursor.execute(FUNCTION_SQL)
            cursor.execute(TRIGGER_SQL)
            made = True
        scrubbed = 0
        if scrub or made:
            cursor.execute(SCRUB_SQL)
            scrubbed = max(cursor.rowcount, 0)
    state = "trigger added" if made else "trigger in place"
    return f"records are metadata only: {state}, {scrubbed} older rows scrubbed"


def calls_between(start: datetime, end: datetime) -> list[Call]:
    """The recorded calls that started in [start, end)."""
    naive = [moment.astimezone(UTC).replace(tzinfo=None) for moment in (start, end)]
    with _connect() as connection, connection.cursor() as cursor:
        cursor.execute(ROWS_SQL, naive)
        return [call_from_row(row) for row in cursor.fetchall()]


class RedisStore(Store):
    """The :class:`Store` in the gateway's Redis."""

    def __init__(self, client: str = "") -> None:
        from redis import Redis

        self._client = client
        self._redis = Redis(
            host=os.environ.get("SPEND_CAP_REDIS_HOST", "redis"),
            port=int(os.environ.get("SPEND_CAP_REDIS_PORT", "6379")),
            password=os.environ.get("REDIS_PASSWORD") or None,
            socket_timeout=3,
            socket_connect_timeout=3,
            decode_responses=True,
        )

    def window(self, budget: float) -> Window:
        """The count spend_cap.py keeps, and its expiry."""
        pipe = self._redis.pipeline(transaction=True)
        pipe.get(window_key(self._client))
        pipe.pttl(window_key(self._client))
        spent, ttl = pipe.execute()
        if spent is None or ttl is None or int(ttl) <= 0:
            return Window(0.0, budget)
        renews = datetime.now(UTC) + timedelta(milliseconds=int(ttl))
        return Window(float(spent), budget, renews.replace(microsecond=0))

    def claim(self, key: str, *, value: str = "1", ms: int | None) -> bool:
        """SET NX, with an expiry unless ``ms`` is None."""
        px = None if ms is None else max(ms, 1)
        return bool(self._redis.set(key, value, nx=True, px=px))

    def release(self, key: str) -> None:
        """DEL."""
        self._redis.delete(key)

    def get(self, key: str) -> str | None:
        """GET."""
        value = self._redis.get(key)
        return None if value is None else str(value)


def _budget(env: Mapping[str, str]) -> float:
    return float(env.get("DEMO_DAILY_BUDGET_USD") or "1.00")


def show(env: Mapping[str, str], now: datetime, client: str = "") -> str:
    """The report, read from the records and Redis; one client's when ``client`` is given."""
    start = day_start(now) - timedelta(days=DAYS - 1)
    calls = calls_between(start, now + timedelta(minutes=1))
    budget = _budget(env)
    if client:
        calls = [call for call in calls if call.client == client]
        budget = client_budgets(env).get(client, budget)
    return report(calls, RedisStore(client).window(budget), now)


def month_start(text: str) -> date:
    """The first day of ``text`` (YYYY-MM); ValueError for anything else."""
    return datetime.strptime(text, "%Y-%m").replace(tzinfo=UTC).date()


def monthly(env: Mapping[str, str], first: date) -> str:
    """Every client's cost in the UTC month starting ``first``."""
    after = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    start = datetime(first.year, first.month, 1, tzinfo=UTC)
    end = datetime(after.year, after.month, 1, tzinfo=UTC)
    return monthly_report(calls_between(start, end), first)


def client_budgets(env: Mapping[str, str]) -> dict[str, float]:
    """Each client's daily cap, from SPEND_CLIENTS (JSON); empty on a single-client stack."""
    return {entry["name"]: float(entry["budget"]) for entry in _clients(env)}


def _clients(env: Mapping[str, str]) -> list[dict[str, Any]]:
    """SPEND_CLIENTS' checked entries: name, organisation, budget (US dollars) and alert_url."""
    text = env.get("SPEND_CLIENTS", "")
    if not text:
        return []
    entries = json.loads(text)
    checked = []
    for entry in entries:
        if not CLIENT_NAME.fullmatch(str(entry.get("name", ""))) or float(entry["budget"]) <= 0:
            raise ValueError("SPEND_CLIENTS holds an entry that is not a client")
        checked.append(entry)
    return checked


def _log(text: str) -> None:
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"{stamp} spend-watch: {text}", flush=True)


def _sender(url: str, what: str) -> Callable[[str], None] | None:
    """A function posting to the Discord webhook ``url`` names, or None (logged) when it is none."""
    webhook = discord_webhook(url)
    if url and webhook is None:
        _log(
            f"{what} is not a Discord webhook: spend alerts and the daily summary "
            "go to Discord only, so they are off"
        )
    elif webhook is None:
        _log(f"no {what}: spend alerts and the daily summary are off")
    if webhook is None:
        return None

    def send(text: str) -> None:
        post(webhook, text)

    return send


def _calls_of(client: str, start: datetime, end: datetime) -> list[Call]:
    calls = calls_between(start, end)
    return [call for call in calls if call.client == client] if client else calls


def watch(env: Mapping[str, str]) -> None:
    """Every SPEND_WATCH_SECONDS (60): ensure the trigger, then one :class:`Watch` step each.

    One watch for the stack, or with SPEND_CLIENTS one per client, each with its
    own cap, alert URL and Redis claims.
    """
    every = float(env.get("SPEND_WATCH_SECONDS") or "60")
    clients = _clients(env)
    plan: list[tuple[str, str, float, Callable[[str], None] | None]] = []
    if "SPEND_CLIENTS" in env:
        for entry in clients:
            name = entry["name"]
            plan.append(
                (
                    name,
                    str(entry.get("organisation") or ""),
                    float(entry["budget"]),
                    _sender(str(entry.get("alert_url") or ""), f"alert URL for {name}"),
                )
            )
    else:
        plan.append(
            (
                "",
                env.get("SPEND_ORGANISATION", ""),
                _budget(env),
                _sender(env.get("DEMO_ALERT_URL", ""), "DEMO_ALERT_URL"),
            )
        )

    def build(name: str, organisation: str, budget: float, send: Callable[[str], None]) -> Watch:
        def calls_on(day: date) -> list[Call]:
            start = datetime(day.year, day.month, day.day, tzinfo=UTC)
            return _calls_of(name, start, start + timedelta(days=1))

        def month_calls(first: date, after: date) -> list[Call]:
            return _calls_of(
                name,
                datetime(first.year, first.month, 1, tzinfo=UTC),
                datetime(after.year, after.month, 1, tzinfo=UTC),
            )

        return Watch(
            RedisStore(name),
            budget,
            organisation,
            send,
            calls_on,
            client=name,
            month_calls=month_calls if name else None,
            log=_log,
        )

    snapshot_path = env.get("SPEND_SNAPSHOT", "")
    watchers: dict[str, Watch] = {}
    scrub = True
    while True:
        try:
            # The first pass scrubs and says so; later ones only check the trigger.
            done = ensure(scrub=scrub)
            if scrub:
                _log(done)
            scrub = False
            for name, organisation, budget, send in plan:
                if send is None:
                    continue
                if name not in watchers:
                    watchers[name] = build(name, organisation, budget, send)
                watchers[name].step(datetime.now(UTC), time.monotonic())
            if snapshot_path and "SPEND_CLIENTS" not in env:
                now = datetime.now(UTC)
                start = day_start(now) - timedelta(days=DAYS - 1)
                calls = calls_between(start, now + timedelta(minutes=1))
                write_snapshot(
                    snapshot_path, snapshot(calls, RedisStore().window(_budget(env)), now)
                )
        except LookupError as exc:
            _log(f"waiting: {exc}")
        except Exception as exc:
            _log(f"could not check the spend ({type(exc).__name__}); trying again")
        time.sleep(every)


def main(argv: Sequence[str]) -> int:
    """Run ``ensure``, ``show`` or ``watch``."""
    command = argv[0] if argv else ""
    env = os.environ
    if command == "ensure":
        for attempt in range(30):
            try:
                print(ensure())
                return 0
            except LookupError:
                if attempt == 29:
                    raise
                time.sleep(2)
    if command == "show" and len(argv) <= 2:
        try:
            client = argv[1] if len(argv) == 2 else ""
            if client and not CLIENT_NAME.fullmatch(client):
                print("spend_report.py: not a client name", file=sys.stderr)
                return 2
            sys.stdout.write(show(env, datetime.now(UTC), client))
        except Exception as exc:
            print(f"could not read the gateway's records ({type(exc).__name__})", file=sys.stderr)
            return 1
        return 0
    if command == "monthly" and len(argv) <= 2:
        try:
            first = (
                month_start(argv[1])
                if len(argv) == 2
                else day_start(datetime.now(UTC)).date().replace(day=1)
            )
            sys.stdout.write(monthly(env, first))
        except ValueError:
            print("spend_report.py: the month is YYYY-MM", file=sys.stderr)
            return 2
        except Exception as exc:
            print(f"could not read the gateway's records ({type(exc).__name__})", file=sys.stderr)
            return 1
        return 0
    if command == "watch":
        watch(env)
        return 0
    if command == "is-discord":
        # For demo.sh settings: whether the URL on stdin gets the spend alerts.
        return 0 if discord_webhook(sys.stdin.read()) else 1
    print(
        "usage: spend_report.py ensure | show [CLIENT] | monthly [YYYY-MM] | watch | is-discord",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
