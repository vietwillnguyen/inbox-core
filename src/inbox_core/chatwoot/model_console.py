"""The console's Model and cost view, and the two changes it can make at run time.

The view is built from three things, none of which holds message text:

- the spend snapshot the gateway's spend watch writes every minute (route,
  channel and purpose names with counts and cost; ``deploy/demo/litellm/spend_report.py``);
- the secret store's non-secret facts: the route order, each key's last four
  characters, tier and credit;
- the last change request and the host's result for it.

**Changes.** An administrator reorders the routes or replaces one route's key.
This service writes the new value to the secret store (Parameter Store on AWS)
(through the host's settings broker, so this service holds no cloud credentials)
and then a *change request*. It cannot restart anything: a root timer on the
host reads the request, runs ``inbox-core-deploy reload-models`` (the gateway
alone restarts and every channel is checked), puts the old values back in the
secret store when a check fails, and writes the *result*. Nothing here rebuilds
an image or replaces a server.

**Keys.** A key arrives once, is written to the store and is never returned,
logged or put in an audit record; only its last four characters are shown.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import socket
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

__all__ = [
    "BrokerParameterStore",
    "CreditInfo",
    "CreditReader",
    "ModelChangeError",
    "ModelConsole",
    "ParameterStore",
    "SettingsBrokerError",
    "openrouter_credit",
]

logger = logging.getLogger("inbox_core.chatwoot")

ROUTES = ("gemini", "openrouter", "stand-in")
"""The routes the gateway knows (deploy/demo/litellm/routes.py), in no order."""

KEY_PARAMETER = {"gemini": "gemini-api-key", "openrouter": "openrouter-api-key"}
"""The secret-store parameter that holds each billed or free route's key."""

MODELS = "models"
TIERS = "model-keys"
REQUEST = "model-change"
RESULT = "model-change-result"

TIER_NAMES = ("free", "billed")

STALE_REQUEST = timedelta(minutes=15)
"""A request the host has not picked up by now is taken as lost, so a new change may replace it."""

SNAPSHOT_STALE = timedelta(minutes=10)
"""How old the spend snapshot may be before the view says the spend watch is not running."""

_KEY = re.compile(r"[\x21-\x7e]{8,512}")
_OUTCOMES = {
    "applied": "applied",
    "reverted": "reverted",
    "revert-failed": "revert-failed",
    "failed": "failed",
}


class ModelChangeError(ValueError):
    """A change refused, with the HTTP status and a sentence that never echoes a key."""

    def __init__(self, status: int, error: str) -> None:
        super().__init__(error)
        self.status = status
        self.error = error


class ParameterStore(Protocol):
    """The secret store: named values, some of them secrets."""

    def get(self, name: str) -> str | None:
        """The value, decrypted, or None when there is none."""

    def put(self, name: str, value: str, *, secret: bool) -> None:
        """Write ``value``, replacing any earlier one; ``secret`` values are stored encrypted."""


class SettingsBrokerError(RuntimeError):
    """The host's settings broker could not be reached or refused the call."""


class BrokerParameterStore:
    """The secret store, reached through the host's settings broker on a Unix socket.

    The host holds the permission to write Parameter Store; this service does
    not hold AWS credentials. The broker answers only for the few parameters
    the console changes (``deploy/aws/files/ssm-settings.py``), one JSON line
    each way.
    """

    def __init__(self, path: str, *, timeout: float = 20.0) -> None:
        self._path = path
        self._timeout = timeout

    def _call(self, request: Mapping[str, Any]) -> Any:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(self._timeout)
                connection.connect(self._path)
                connection.sendall(json.dumps(request).encode() + b"\n")
                connection.shutdown(socket.SHUT_WR)
                raw = b""
                while chunk := connection.recv(65536):
                    raw += chunk
        except OSError as exc:
            raise SettingsBrokerError(
                f"the settings broker is not reachable ({type(exc).__name__})"
            ) from None
        try:
            answer = json.loads(raw)
        except ValueError:
            raise SettingsBrokerError("the settings broker answered with something else") from None
        if not isinstance(answer, dict) or answer.get("ok") is not True:
            raise SettingsBrokerError("the settings broker refused the call")
        return answer.get("value")

    def get(self, name: str) -> str | None:
        """The parameter's value, or None when there is none."""
        value = self._call({"op": "get", "name": name})
        return value if isinstance(value, str) else None

    def put(self, name: str, value: str, *, secret: bool) -> None:
        """Overwrite the parameter; keys and requests are stored encrypted."""
        self._call({"op": "put", "name": name, "value": value, "secret": secret})


@dataclass(frozen=True)
class CreditInfo:
    """What a provider says about a key's allowance; any part may be unknown."""

    free_tier: bool | None = None
    remaining: str = ""


CreditReader = Callable[[str, str], CreditInfo | None]
"""``(route, key)`` to what the provider reports, or None when it reports nothing."""


def openrouter_credit(route: str, key: str) -> CreditInfo | None:
    """OpenRouter's own key endpoint; Google reports no credit for a Gemini key."""
    if route != "openrouter":
        return None
    import httpx

    try:
        response = httpx.get(
            "https://openrouter.ai/api/v1/key",
            headers={"Authorization": f"Bearer {key}"},
            timeout=5,
        )
        response.raise_for_status()
        data = response.json()["data"]
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None
    left = data.get("limit_remaining")
    remaining = (
        f"{float(left):.2f} US dollars left"
        if isinstance(left, int | float) and not isinstance(left, bool)
        else "no limit set"
    )
    free = data.get("is_free_tier")
    return CreditInfo(free if isinstance(free, bool) else None, remaining)


def _last_four(key: str) -> str:
    return key[-4:] if len(key) >= 8 else ""


def _json(raw: str | None) -> dict[str, Any]:
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _number(value: object) -> float:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0.0


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _table(raw: object) -> list[dict[str, Any]]:
    """The snapshot's ``{name: tally}`` as rows, each field of its own type."""
    if not isinstance(raw, dict):
        return []
    rows = []
    for name, tally in raw.items():
        if not isinstance(name, str) or not isinstance(tally, dict):
            continue
        rows.append(
            {
                "name": name,
                "calls": _count(tally.get("calls")),
                "failed": _count(tally.get("failed")),
                "fallbacks": _count(tally.get("fallbacks")),
                "cost": _number(tally.get("cost")),
            }
        )
    return rows


class ModelConsole:
    """Reads the Model and cost view and applies its two changes."""

    def __init__(
        self,
        store: ParameterStore | None,
        snapshot: Path | None = None,
        *,
        credit: CreditReader | None = None,
    ) -> None:
        self._store = store
        self._snapshot = snapshot
        self._credit = credit or (lambda route, key: None)

    # ---- reading ------------------------------------------------------------

    def _spend(self, now: datetime) -> dict[str, Any]:
        """The snapshot, field by field of its own type; ``kept`` False when there is none."""
        empty: dict[str, Any] = {"kept": False, "fresh": False, "at": ""}
        if self._snapshot is None:
            return empty
        try:
            data = json.loads(self._snapshot.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return empty
        if not isinstance(data, dict):
            return empty
        at = data.get("at")
        try:
            moment = datetime.fromisoformat(at) if isinstance(at, str) else None
        except ValueError:
            moment = None
        answering = data.get("answering")
        today = data["today"] if isinstance(data.get("today"), dict) else {}
        week = data["week"] if isinstance(data.get("week"), dict) else {}
        return {
            "kept": True,
            "fresh": moment is not None and now - moment <= SNAPSHOT_STALE,
            "at": at if isinstance(at, str) else "",
            "budget": _number(data.get("budget")),
            "spent": _number(data.get("spent")),
            "renews": data.get("renews") if isinstance(data.get("renews"), str) else "",
            "answering": answering if isinstance(answering, str) else "",
            "today": {"calls": _count(today.get("calls")), "cost": _number(today.get("cost"))},
            "by": {name: _table(week.get(name)) for name in ("route", "channel", "purpose")},
            "fallbacks": _count(data.get("fallbacks_week")),
        }

    def _order(self, store: ParameterStore) -> list[str]:
        """The configured route order, first route first."""
        return [item for item in (store.get(MODELS) or "").split(",") if item in ROUTES]

    def _key_row(
        self, store: ParameterStore, route: str, tiers: Mapping[str, Any]
    ) -> dict[str, Any]:
        if route not in KEY_PARAMETER:
            return {
                "route": route,
                "needs_key": False,
                "present": False,
                "last_four": "",
                "tier": "",
                "credit": "",
                "expires": "",
            }
        key = store.get(KEY_PARAMETER[route])
        has = bool(key and key.strip() and not key.startswith("REPLACE_ME"))
        known = tiers[route] if isinstance(tiers.get(route), dict) else {}
        tier = str(known.get("tier")) if known.get("tier") in TIER_NAMES else ""
        info = self._credit(route, key) if has and key else None
        if not tier and info is not None and info.free_tier is not None:
            tier = "free" if info.free_tier else "billed"
        expires = known.get("expires")
        return {
            "route": route,
            "needs_key": True,
            "present": has,
            "last_four": _last_four(key) if has and key else "",
            "tier": tier,
            "credit": info.remaining if info else "",
            "expires": expires if isinstance(expires, str) else "",
        }

    def _change(self, store: ParameterStore, now: datetime) -> dict[str, Any]:
        request = _json(store.get(REQUEST))
        result = _json(store.get(RESULT))
        ident = request.get("id")
        if not isinstance(ident, str):
            return {"state": "none", "what": "", "at": "", "id": ""}
        kind = request.get("kind")
        route = request.get("route")
        what = f"the {route} key" if kind == "key" and isinstance(route, str) else "the route order"
        at = str(request["at"]) if isinstance(request.get("at"), str) else ""
        if result.get("id") == ident and result.get("outcome") in _OUTCOMES:
            return {
                "state": _OUTCOMES[result["outcome"]],
                "what": what,
                "at": result.get("at") if isinstance(result.get("at"), str) else at,
                "id": ident,
            }
        return {
            "state": "pending" if not _stale(at, now) else "lost",
            "what": what,
            "at": at,
            "id": ident,
        }

    def view(self, now: datetime) -> dict[str, Any]:
        """Everything the view draws. A store that cannot be read is a view that says so."""
        spend = self._spend(now)
        base: dict[str, Any] = {
            "can_change": self._store is not None,
            "spend": spend,
            "routes": [],
            "change": {"state": "none", "what": "", "at": "", "id": ""},
            "store_error": False,
        }
        store = self._store
        if store is None:
            return base
        try:
            order = self._order(store)
            tiers = _json(store.get(TIERS))
            base["routes"] = [
                {
                    "order": index * 10 + 10,
                    "answered": route == spend.get("answering"),
                    **self._key_row(store, route, tiers),
                }
                for index, route in enumerate(order)
            ]
            base["change"] = self._change(store, now)
        except Exception as exc:
            logger.warning(
                "model view: the secret store could not be read (%s)", type(exc).__name__
            )
            base["store_error"] = True
        return base

    # ---- changing -----------------------------------------------------------

    def _require_store(self) -> ParameterStore:
        if self._store is None:
            raise ModelChangeError(503, "this service has no secret store to change")
        return self._store

    def _idle(self, store: ParameterStore, now: datetime) -> None:
        state = self._change(store, now)["state"]
        if state == "pending":
            raise ModelChangeError(
                409, "the last change is still being applied; wait for its result"
            )

    def _request(
        self,
        store: ParameterStore,
        *,
        kind: str,
        route: str,
        previous: Mapping[str, str | None],
        by: str,
        now: datetime,
    ) -> str:
        ident = secrets.token_hex(8)
        body = {
            "id": ident,
            "kind": kind,
            "route": route,
            "at": now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "by": by,
            "previous": dict(previous),
        }
        # Written last: the host acts on the request, so everything it needs is already stored.
        store.put(REQUEST, json.dumps(body, sort_keys=True), secret=True)
        return ident

    def reorder(self, order: Sequence[str], *, by: str, now: datetime) -> dict[str, Any]:
        """Write a new route order; every route in it that needs a key must have one."""
        store = self._require_store()
        routes = list(order)
        if not routes or len(set(routes)) != len(routes) or any(r not in ROUTES for r in routes):
            raise ModelChangeError(422, "name each route once: gemini, openrouter or stand-in")
        self._idle(store, now)
        for route in routes:
            if route in KEY_PARAMETER:
                key = store.get(KEY_PARAMETER[route])
                if not key or not key.strip() or key.startswith("REPLACE_ME"):
                    raise ModelChangeError(
                        422, f"the {route} route has no key; replace its key first"
                    )
        previous = store.get(MODELS)
        if previous is not None and previous.split(",") == routes:
            raise ModelChangeError(422, "that is already the order")
        try:
            store.put(MODELS, ",".join(routes), secret=False)
            ident = self._request(
                store, kind="order", route="", previous={"models": previous}, by=by, now=now
            )
        except Exception as exc:
            logger.warning("route order not written (%s)", type(exc).__name__)
            raise ModelChangeError(502, "the secret store refused the change") from None
        logger.info("route order changed by %s: %s", by, ",".join(routes))
        return {"id": ident, "state": "pending"}

    def replace_key(
        self, route: str, key: str, *, tier: str, expires: str, by: str, now: datetime
    ) -> dict[str, Any]:
        """Write one route's key once, with its tier; the key itself is never returned."""
        store = self._require_store()
        if route not in KEY_PARAMETER:
            raise ModelChangeError(422, "that route has no key")
        if not _KEY.fullmatch(key):
            raise ModelChangeError(422, "a key is one line of 8 to 512 visible characters")
        if tier not in TIER_NAMES:
            raise ModelChangeError(422, "say whether the key is free or billed")
        if expires:
            try:
                datetime.fromisoformat(expires)
            except ValueError:
                raise ModelChangeError(
                    422, "the credit end date is a date such as 2027-03-15"
                ) from None
        self._idle(store, now)
        try:
            previous = store.get(KEY_PARAMETER[route])
            before = store.get(TIERS)
            tiers = _json(before)
            tiers[route] = {"tier": tier, "expires": expires}
            store.put(KEY_PARAMETER[route], key, secret=True)
            store.put(TIERS, json.dumps(tiers, sort_keys=True), secret=False)
            ident = self._request(
                store,
                kind="key",
                route=route,
                previous={"key": previous, "tiers": before},
                by=by,
                now=now,
            )
        except Exception as exc:
            logger.warning("%s key not written (%s)", route, type(exc).__name__)
            raise ModelChangeError(502, "the secret store refused the change") from None
        logger.info("%s key replaced by %s", route, by)
        return {"id": ident, "state": "pending", "last_four": _last_four(key)}


def _stale(at: str, now: datetime) -> bool:
    try:
        return now - datetime.fromisoformat(at) > STALE_REQUEST
    except ValueError:
        return False
