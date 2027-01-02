"""The shared gateway's per-client models and keys, changed while it runs.

Run inside the gateway's container by deploy/hosted/inbox-core-host, which hands
it one client's wanted state as JSON on standard input (the provider keys and
the client's gateway key are in it, never on a command line):

  gateway.py apply    add the client's routes and key beside what it has now
  gateway.py check    call each added route once, by itself, then the group with the key
  gateway.py settle   drop every earlier generation of routes and every earlier key
  gateway.py abort    drop what the apply added, so the earlier routes serve alone
  gateway.py routes   print what the gateway serves for the client, first route first
  gateway.py remove   drop the client's routes and keys

The routes are LiteLLM's stored models (/model/new, /model/delete), so the
gateway is never restarted. One client is one model group, ``assistant-<name>``,
and one gateway key limited to that group, whose metadata carries the client's
name and its daily cap for spend_cap.py. The key's value is the client's
INBOX_CORE_MODEL_API_KEY, read from Parameter Store by the host.

A change is added before anything is taken away. Each apply adds a new
generation of the group's deployments with lower ``order`` values than the
generation before, so it serves first and the earlier one is still the fallback
behind it; a stored model's partial update drops its ``order`` (probed on
v1.103.2), which is why a change is a new generation and not an edit. ``settle``
removes the earlier generations and keys once the client's checks passed (it is
safe to repeat, so a run that stopped half way is finished by the next one); ``abort``
removes the new one, which puts the earlier order back with nothing to restore.

A deployment's id is ``<group>--g<generation>-<digest>-<route>``: the digest is
of the routes, models and provider keys, so a repeated apply of an unchanged
state changes nothing. A key's alias is ``<name>-<digest of the key>``, so a
rotated key is a second key until ``settle`` removes the first.

Nothing here prints a key, a provider's error text or a message: failures name
the step, the route and the HTTP status.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import routes as route_table

NAME = re.compile(r"[a-z][a-z0-9-]{1,30}")
KEY = re.compile(r"sk-[A-Za-z0-9_-]{16,200}")
DEPLOYMENT = re.compile(r"--g(\d{4})-([0-9a-f]{12})-(.+)$")
FIRST_ORDER = 1_000_000
GENERATION_STEP = 100
MAX_GENERATION = 9000
CHECK_TIMEOUT = 30
BASE = "http://127.0.0.1:4000"

Request = Callable[[str, str, dict[str, Any] | None], Any]


class GatewayError(RuntimeError):
    """A step the gateway refused or could not do; the message holds no secret or text."""


def group_of(client: str) -> str:
    """The client's model group, the one name its service asks for."""
    if not NAME.fullmatch(client):
        raise GatewayError("the client name is not a client name")
    return f"assistant-{client}"


def embedding_group_of(client: str) -> str:
    """The client's embedding group, beside its chat group, on the billed Gemini key only."""
    return f"embedding-{group_of(client)[len('assistant-') :]}"


def wants_embedding(spec: dict[str, Any]) -> bool:
    """A client that has the gemini route gets an embedding group, as the demo does."""
    return "gemini" in spec["routes"]


def key_alias(client: str, key: str) -> str:
    """The alias of this value of the client's key; the digest is not reversible to the key."""
    return f"{client}-{hashlib.sha256(key.encode()).hexdigest()[:8]}"


def _digest(spec: dict[str, Any]) -> str:
    keys = spec.get("provider_keys") or {}
    parts = [
        [route, (spec.get("models") or {}).get(route, ""), keys.get(route, "")]
        for route in spec["routes"]
    ]
    if wants_embedding(spec):
        parts.append(["embedding", spec.get("embedding_model") or "", keys.get("gemini", "")])
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:12]


def check_spec(spec: dict[str, Any]) -> None:
    """Raise GatewayError unless ``spec`` is a state this module may apply."""
    group_of(str(spec.get("client", "")))
    routes = spec.get("routes")
    if not isinstance(routes, list) or not routes or len(set(routes)) != len(routes):
        raise GatewayError("routes must be a list of different route names")
    for name in routes:
        try:
            route_table.stored_deployment(
                name,
                group="g",
                deployment_id="i",
                order=1,
                api_key=(spec.get("provider_keys") or {}).get(name, ""),
                model=(spec.get("models") or {}).get(name),
                allow_stand_in=bool(spec.get("allow_stand_in")),
            )
        except ValueError as error:
            raise GatewayError(str(error)) from None
    if wants_embedding(spec):
        try:
            route_table.stored_embedding(
                group="g",
                deployment_id="i",
                order=1,
                api_key=(spec.get("provider_keys") or {}).get("gemini", ""),
                model=spec.get("embedding_model"),
            )
        except ValueError as error:
            raise GatewayError(str(error)) from None
    if not KEY.fullmatch(str(spec.get("client_key", ""))):
        raise GatewayError("the client's key must look like sk-... (at least 16 characters)")
    cap = spec.get("cap_usd")
    if isinstance(cap, bool) or not isinstance(cap, (int, float)) or not 0 < cap <= 100000:
        raise GatewayError("cap_usd must be a number of US dollars above 0")


class Gateway:
    """The gateway's admin API for one client, through ``request(method, path, body)``."""

    def __init__(self, request: Request) -> None:
        self._request = request

    # --- reading ---------------------------------------------------------
    def deployments(self, client: str) -> list[dict[str, Any]]:
        """The client's deployments, first served first: id, generation, digest, route and kind."""
        group, embedding = group_of(client), embedding_group_of(client)
        data = self._request("GET", "/v1/model/info", None)["data"]
        found = []
        for model in data:
            ident = str((model.get("model_info") or {}).get("id") or "")
            matched = DEPLOYMENT.search(ident)
            name = model.get("model_name")
            if name not in (group, embedding) or not matched or not ident.startswith(str(name)):
                continue
            order = (model.get("litellm_params") or {}).get("order") or 0
            found.append(
                {
                    "id": ident,
                    "generation": int(matched[1]),
                    "digest": matched[2],
                    "route": matched[3],
                    "embedding": name == embedding,
                    "order": order,
                    "model": (model.get("litellm_params") or {}).get("model") or "",
                }
            )
        return sorted(found, key=lambda row: (row["order"], row["id"]))

    def keys(self, client: str) -> list[dict[str, Any]]:
        """The client's gateway keys (alias, hashed token, cap), by alias."""
        prefix = f"{client}-"
        rows: list[dict[str, Any]] = []
        page = 1
        while True:
            listed = self._request(
                "GET", f"/key/list?return_full_object=true&size=100&page={page}", None
            )
            rows.extend(row for row in listed.get("keys", []) if isinstance(row, dict))
            if page >= int(listed.get("total_pages") or 1):
                break
            page += 1
        return [
            {
                "alias": str(row.get("key_alias")),
                "token": str(row.get("token")),
                "cap": (row.get("metadata") or {}).get("daily_cap_usd"),
                "models": sorted(row.get("models") or []),
                "client": (row.get("metadata") or {}).get("client"),
            }
            for row in rows
            if str(row.get("key_alias") or "").startswith(prefix)
            and (row.get("metadata") or {}).get("client") == client
        ]

    # --- changing --------------------------------------------------------
    def apply(self, spec: dict[str, Any]) -> dict[str, Any]:
        """Add what ``spec`` wants beside what the client has; say what changed."""
        check_spec(spec)
        client, group = spec["client"], group_of(spec["client"])
        current = self.deployments(client)
        digest = _digest(spec)
        newest = max((row["generation"] for row in current), default=0)
        latest = [row for row in current if row["generation"] == newest]
        chat = [row for row in latest if not row["embedding"]]
        same = (
            bool(latest)
            and all(row["digest"] == digest for row in latest)
            and [row["route"] for row in chat] == spec["routes"]
            and any(row["embedding"] for row in latest) == wants_embedding(spec)
        )
        added: list[str] = []
        if not same:
            generation = newest + 1
            if generation > MAX_GENERATION:
                raise GatewayError(
                    "the group has been changed too many times: remove it and add it again"
                )
            base = FIRST_ORDER - GENERATION_STEP * generation
            try:
                for index, name in enumerate(spec["routes"]):
                    ident = f"{group}--g{generation:04d}-{digest}-{name}"
                    body = route_table.stored_deployment(
                        name,
                        group=group,
                        deployment_id=ident,
                        order=base + 10 * (index + 1),
                        api_key=(spec.get("provider_keys") or {}).get(name, ""),
                        model=(spec.get("models") or {}).get(name),
                        allow_stand_in=bool(spec.get("allow_stand_in")),
                    )
                    self._request("POST", "/model/new", body)
                    added.append(ident)
                if wants_embedding(spec):
                    ident = f"{embedding_group_of(client)}--g{generation:04d}-{digest}-gemini"
                    self._request(
                        "POST",
                        "/model/new",
                        route_table.stored_embedding(
                            group=embedding_group_of(client),
                            deployment_id=ident,
                            order=base,
                            api_key=(spec.get("provider_keys") or {}).get("gemini", ""),
                            model=spec.get("embedding_model"),
                        ),
                    )
                    added.append(ident)
            except GatewayError:
                self.abort(client, added, "")
                raise
        alias = key_alias(client, spec["client_key"])
        models = sorted([group, embedding_group_of(client)] if wants_embedding(spec) else [group])
        existing = self.keys(client)
        wanted = next((row for row in existing if row["alias"] == alias), None)
        created = ""
        try:
            if wanted is None:
                self._request(
                    "POST",
                    "/key/generate",
                    {
                        "key": spec["client_key"],
                        "key_alias": alias,
                        "models": models,
                        "metadata": {"client": client, "daily_cap_usd": spec["cap_usd"]},
                    },
                )
                created = alias
            elif wanted["cap"] != spec["cap_usd"] or wanted["models"] != models:
                self._request(
                    "POST",
                    "/key/update",
                    {
                        "key": wanted["token"],
                        "models": models,
                        "metadata": {"client": client, "daily_cap_usd": spec["cap_usd"]},
                    },
                )
        except GatewayError:
            self.abort(client, added, created)
            raise
        return {
            "routes_changed": not same,
            "key_changed": wanted is None,
            "cap_changed": wanted is not None and wanted["cap"] != spec["cap_usd"],
            "models_changed": wanted is not None and wanted["models"] != models,
            "added": added,
            "created_key": created,
        }

    def check(self, client: str, ids: list[str], key: str = "") -> list[str]:
        """Call each deployment of ``ids`` once, alone, then the group with ``key``.

        Returns the routes that did not answer, and ``key`` when the group did
        not answer to it. The deployments are called by id with the master key
        so a route that fails is not hidden by the earlier generation behind it.
        """
        failed = []
        for ident in ids:
            matched = DEPLOYMENT.search(ident)
            embedding = ident.startswith(embedding_group_of(client))
            if not (embedding or ident.startswith(group_of(client))) or not matched:
                raise GatewayError("not one of the client's deployments")
            try:
                self._ping(ident, client, self._request, embedding)
            except GatewayError:
                failed.append("embedding" if embedding else matched[3])
        if key and not failed:
            try:
                self._ping(group_of(client), client, self._request_with(key))
                if any(ident.startswith(embedding_group_of(client)) for ident in ids):
                    self._ping(embedding_group_of(client), client, self._request_with(key), True)
            except GatewayError:
                failed.append("the client's key")
        return failed

    def _request_with(self, key: str) -> Request:
        return lambda method, path, body: self._keyed(key, method, path, body)

    def _keyed(self, key: str, method: str, path: str, body: dict[str, Any] | None) -> Any:
        return http_request(method, path, body, key)

    @staticmethod
    def _ping(model: str, client: str, request: Request, embedding: bool = False) -> None:
        if embedding:
            request(
                "POST",
                "/v1/embeddings",
                {
                    "model": model,
                    "input": "ping",
                    "metadata": {"tags": [f"client:{client}", "purpose:check"]},
                },
            )
            return
        request(
            "POST",
            "/v1/chat/completions",
            {
                "model": model,
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 4,
                "metadata": {"tags": [f"client:{client}", "purpose:check"]},
            },
        )

    def settle(self, client: str, client_key: str) -> None:
        """Remove every generation but the newest, and every key but the one in use."""
        rows = self.deployments(client)
        newest = max((row["generation"] for row in rows), default=0)
        for row in rows:
            if row["generation"] != newest:
                self._request("POST", "/model/delete", {"id": row["id"]})
        keep = key_alias(client, client_key)
        self._delete_keys(
            client, [row["alias"] for row in self.keys(client) if row["alias"] != keep]
        )

    def abort(self, client: str, added: list[str], created_key: str) -> None:
        """Remove what an apply added, which puts the earlier routes and key back as they were."""
        ours = {row["id"] for row in self.deployments(client)}
        for ident in added:
            if ident in ours:
                self._request("POST", "/model/delete", {"id": ident})
        if created_key:
            self._delete_keys(client, [created_key])

    def remove(self, client: str) -> None:
        """Remove the client's routes and keys."""
        for row in self.deployments(client):
            self._request("POST", "/model/delete", {"id": row["id"]})
        self._delete_keys(client, [row["alias"] for row in self.keys(client)])

    def _delete_keys(self, client: str, aliases: list[str]) -> None:
        mine = {row["alias"] for row in self.keys(client)}
        wanted = [alias for alias in aliases if alias in mine]
        if wanted:
            self._request("POST", "/key/delete", {"key_aliases": wanted})

    def listing(self, client: str) -> str:
        """The routes served, in ``demo.sh reload-models``' words: one line per route."""
        rows = [row for row in self.deployments(client) if not row["embedding"]]
        if not rows:
            return "  none: the gateway serves no route for this client\n"
        newest = max(row["generation"] for row in rows)
        serving = [row for row in rows if row["generation"] == newest] or rows
        return "".join(
            f"  order {10 * (index + 1):<4} {row['route']:<12} {row['model']}\n"
            for index, row in enumerate(serving)
        )


def http_request(method: str, path: str, body: dict[str, Any] | None, key: str = "") -> Any:
    """Call the gateway's API as its master key (from this environment), or as ``key``.

    Raises GatewayError naming the path and status; the response's text, which
    could echo a request, is never read into the message.
    """
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(  # noqa: S310 - the gateway's loopback address
        BASE + path,
        data=data,
        method=method,
        headers={
            "Authorization": "Bearer " + (key or os.environ["LITELLM_MASTER_KEY"]),
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=CHECK_TIMEOUT) as response:  # noqa: S310
            return json.loads(response.read() or b"null")
    except urllib.error.HTTPError as error:
        raise GatewayError(f"{method} {path.split('?')[0]} answered {error.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise GatewayError(f"{method} {path.split('?')[0]} could not be reached") from None


def main(argv: list[str]) -> int:
    """Run one command; JSON in on standard input, JSON or text out. Exit 1 for a refused step."""
    command = argv[0] if argv else ""
    gateway = Gateway(http_request)
    try:
        spec = json.loads(sys.stdin.read() or "{}")
        if command == "apply":
            print(json.dumps(gateway.apply(spec)))
        elif command == "check":
            failed = gateway.check(spec["client"], spec["added"], spec.get("client_key", ""))
            if failed:
                print(f"routes that did not answer: {', '.join(failed)}", file=sys.stderr)
                return 1
        elif command == "settle":
            gateway.settle(spec["client"], spec["client_key"])
        elif command == "abort":
            gateway.abort(spec["client"], spec["added"], spec.get("created_key", ""))
        elif command == "remove":
            gateway.remove(spec["client"])
        elif command == "routes":
            sys.stdout.write(gateway.listing(spec["client"]))
        else:
            print(
                "usage: gateway.py apply|check|settle|abort|remove|routes < JSON", file=sys.stderr
            )
            return 2
    except GatewayError as error:
        print(f"gateway.py {command}: {error}", file=sys.stderr)
        return 1
    except (KeyError, ValueError):
        print(f"gateway.py {command}: the state given is incomplete", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
