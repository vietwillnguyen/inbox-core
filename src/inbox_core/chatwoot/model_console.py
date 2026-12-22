"""The console's Model and cost view, and the two changes it can make at run time.

The view is built from three things, none of which holds message text:

- the spend snapshot the gateway's spend watch writes every minute (route,
  channel and purpose names with counts and cost; ``deploy/demo/litellm/spend_report.py``);
- the secret store's non-secret facts, in one read through the host's settings
  broker: the route order, each key's last four characters, tier and credit;
- the last change request and the host's result for it.

**Changes.** An administrator reorders the routes or replaces one route's key.
This service sends the new value to the host's settings broker, which writes
the secret store (Parameter Store on AWS), so this service holds no cloud
credentials, and then a *change request*. It cannot restart anything: a timer on
the host reads the request, runs ``inbox-core-deploy reload-models`` (the gateway
alone restarts and every channel is checked), puts the old values back when a
check fails, and writes the *result*. Nothing here rebuilds an image or replaces
a server.

**Keys.** A key goes to the broker once and is never read back, logged or put in
an audit record; the broker answers only whether a key is set and its last four
characters. The service never holds a provider key.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import socket
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

__all__ = [
    "BrokerParameterStore",
    "ModelChangeError",
    "ModelConsole",
    "ParameterStore",
    "SettingsBrokerError",
]

logger = logging.getLogger("inbox_core.chatwoot")

ROUTES = ("gemini", "openrouter", "stand-in")
"""The routes the gateway knows (deploy/demo/litellm/routes.py), in no order."""

KEY_PARAMETER = {"gemini": "gemini-api-key", "openrouter": "openrouter-api-key"}
"""The secret-store parameter that holds each billed or free route's key."""

MODELS = "models"
TIERS = "model-keys"
REQUEST = "model-change"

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
    """The host's settings: read as one snapshot, written by name, never a key read back."""

    def read(self) -> dict[str, Any]:
        """The settings as ``models``, ``keys``, ``tiers``, ``request`` and ``result``.

        ``keys`` has, per route, present, last_four, free_tier and remaining; the last
        three of the five are JSON text or None.
        """

    def put(self, name: str, value: str) -> None:
        """Write ``models``, a provider key, ``model-keys`` or ``model-change``."""

    def abandon(self) -> None:
        """Put back every value the change in progress replaced, and forget them."""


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

    def read(self) -> dict[str, Any]:
        """The settings, one call, with no key in them."""
        value = self._call({"op": "view"})
        if not isinstance(value, dict):
            raise SettingsBrokerError("the settings broker answered with something else")
        return value

    def put(self, name: str, value: str) -> None:
        """Write one setting; a key goes to the broker and no further."""
        self._call({"op": "put", "name": name, "value": value})

    def abandon(self) -> None:
        """Have the host put back what the change in progress replaced."""
        self._call({"op": "abandon"})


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
    ) -> None:
        self._store = store
        self._snapshot = snapshot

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

    def _key_row(
        self, route: str, keys: Mapping[str, Any], tiers: Mapping[str, Any]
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
        info = keys[route] if isinstance(keys.get(route), dict) else {}
        has = info.get("present") is True
        last_four = info.get("last_four")
        known = tiers[route] if isinstance(tiers.get(route), dict) else {}
        tier = str(known.get("tier")) if known.get("tier") in TIER_NAMES else ""
        free = info.get("free_tier")
        if not tier and isinstance(free, bool):
            tier = "free" if free else "billed"
        expires = known.get("expires")
        remaining = info.get("remaining")
        return {
            "route": route,
            "needs_key": True,
            "present": has,
            "last_four": last_four if has and isinstance(last_four, str) else "",
            "tier": tier,
            "credit": remaining if isinstance(remaining, str) else "",
            "expires": expires if isinstance(expires, str) else "",
        }

    def _change(self, settings: Mapping[str, Any], now: datetime) -> dict[str, Any]:
        request = _json(settings.get("request"))
        result = _json(settings.get("result"))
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
            settings = store.read()
            order = [i for i in str(settings.get("models") or "").split(",") if i in ROUTES]
            keys = settings["keys"] if isinstance(settings.get("keys"), dict) else {}
            tiers = _json(settings.get("tiers"))
            base["routes"] = [
                {
                    "order": index * 10 + 10,
                    "answered": route == spend.get("answering"),
                    **self._key_row(route, keys, tiers),
                }
                for index, route in enumerate(order)
            ]
            base["change"] = self._change(settings, now)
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

    def _settings(self, store: ParameterStore, now: datetime) -> dict[str, Any]:
        """The settings, refused while the last change is still being applied."""
        try:
            settings = store.read()
        except Exception as exc:
            logger.warning("settings not read (%s)", type(exc).__name__)
            raise ModelChangeError(502, "the secret store could not be read") from None
        if self._change(settings, now)["state"] == "pending":
            raise ModelChangeError(
                409, "the last change is still being applied; wait for its result"
            )
        return settings

    def _write(self, store: ParameterStore, writes: Sequence[tuple[str, str]], what: str) -> None:
        """Send each write in order; one that fails has the host put back what came before."""
        try:
            for name, value in writes:
                store.put(name, value)
        except Exception as exc:
            logger.warning("%s not written (%s)", what, type(exc).__name__)
            try:
                store.abandon()
            except Exception as undo:
                logger.warning("%s not put back (%s)", what, type(undo).__name__)
            raise ModelChangeError(502, "the secret store refused the change") from None

    @staticmethod
    def _request(*, kind: str, route: str, by: str, now: datetime) -> tuple[str, str]:
        ident = secrets.token_hex(8)
        body = {
            "id": ident,
            "kind": kind,
            "route": route,
            "at": now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "by": by,
        }
        return ident, json.dumps(body, sort_keys=True)

    def reorder(self, order: Sequence[str], *, by: str, now: datetime) -> dict[str, Any]:
        """Write a new route order; every route in it that needs a key must have one."""
        store = self._require_store()
        routes = list(order)
        if not routes or len(set(routes)) != len(routes) or any(r not in ROUTES for r in routes):
            raise ModelChangeError(422, "name each route once: gemini, openrouter or stand-in")
        settings = self._settings(store, now)
        keys = settings["keys"] if isinstance(settings.get("keys"), dict) else {}
        for route in routes:
            info = keys.get(route)
            if route in KEY_PARAMETER and not (isinstance(info, dict) and info.get("present")):
                raise ModelChangeError(422, f"the {route} route has no key; replace its key first")
        previous = settings.get("models")
        if isinstance(previous, str) and previous.split(",") == routes:
            raise ModelChangeError(422, "that is already the order")
        ident, request = self._request(kind="order", route="", by=by, now=now)
        # The request goes last: the host acts on it, so everything it needs is already stored.
        self._write(store, [(MODELS, ",".join(routes)), (REQUEST, request)], "route order")
        logger.info("route order changed by %s: %s", by, ",".join(routes))
        return {"id": ident, "state": "pending"}

    def replace_key(
        self, route: str, key: str, *, tier: str, expires: str, by: str, now: datetime
    ) -> dict[str, Any]:
        """Send one route's key once, with its tier; the key itself is never returned."""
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
        settings = self._settings(store, now)
        tiers = _json(settings.get("tiers"))
        tiers[route] = {"tier": tier, "expires": expires}
        ident, request = self._request(kind="key", route=route, by=by, now=now)
        self._write(
            store,
            [
                (KEY_PARAMETER[route], key),
                (TIERS, json.dumps(tiers, sort_keys=True)),
                (REQUEST, request),
            ],
            f"{route} key",
        )
        logger.info("%s key replaced by %s", route, by)
        return {"id": ident, "state": "pending", "last_four": _last_four(key)}


def _stale(at: str, now: datetime) -> bool:
    try:
        return now - datetime.fromisoformat(at) > STALE_REQUEST
    except ValueError:
        return False
