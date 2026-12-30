#!/usr/bin/env python3
"""The host's side of the console's Chatwoot and secret settings, on a Unix socket.

The console cannot hold an administrator's credential, so a publish that changes
what lives in Chatwoot or the secret store asks this broker (one JSON line each
way; the service's ``inbox_core.chatwoot.host_steps`` is its client). It runs as
root beside the client's service and uses only the standard library.

  step_broker.py serve        listen on the socket until stopped

Operations:

  view     the one agent bot (its name), the account's inboxes with
           whether the bot answers each, and each stored secret as set with its
           last four characters. No secret's value.
  steps    do each step in order and stop at the first that fails, answering
           with the reason and the step; every step is safe to repeat:
             bot_profile  rename the bot and/or change its icon, in place
             bot_inbox    attach or detach the bot for one inbox
             secret       store a value under a name
             route_rule   make the automation rule that assigns a conversation opened
                          with a route label to the named team or agent, in the shape of
                          the seed's hand-off rule; refused when a rule already assigns
                          that label, which is then Chatwoot's to change
  routes   the automation rules that assign a hand-off by its route label (label to the
           team or agent it goes to), the account's teams and agents by name, and the
           path of Chatwoot's Automation page. Nothing that is a secret.
  secrets  every stored value, for the service to build a version with; the
           socket's mode (0600, owned by the service's user) is the only reader.

The bot is the account's agent bot whose outgoing address is BOT_URL, the one
the account seed made. It is never created here, so a rename changes that bot
and cannot leave a second one. Chatwoot's API cannot remove a bot's icon, so a
change to no icon is refused with that reason.

Configuration, from the environment: CHATWOOT_URL, CHATWOOT_ACCOUNT_ID,
CHATWOOT_ADMIN_TOKEN (the client's administrator, from the host's token file,
never echoed), BOT_URL, ICONS_DIR (the PNG files named after the icons), STATE_DIR
(holds ``step-secrets.json``, mode 0600), SOCKET, SOCKET_UID.
"""

from __future__ import annotations

import json
import os
import re
import socketserver
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

ICONS = ("heart", "star", "leaf", "sun")
SECRET_NAME = re.compile(r"[A-Z][A-Z0-9_]{1,63}")
SECRET_VALUE = re.compile(r"[\x21-\x7e]{1,2048}")
ROUTE_LABEL = re.compile(r"(?=.{1,64}\Z)route-(?:topic|rule)-[a-z0-9][a-z0-9_-]*")
ASSIGNS_LABEL = "inbox-core-assigns"
RULE_PREFIX = "inbox-core route "
RESERVED = re.compile(r"(INBOX_CORE|CHATWOOT)_(?!HISTORY_TOKEN$)")
MAX_REQUEST = 65536
TIMEOUT = 20

Http = Callable[[str, str, "Mapping[str, Any] | None", "tuple[str, bytes] | None"], Any]


class StepError(Exception):
    """A step that cannot be done; the message is shown to the administrator."""


def chatwoot_http(base: str, token: str) -> Http:
    """A caller for Chatwoot's API: method, path, a JSON body, or a file for the bot's avatar."""

    def call(
        method: str,
        path: str,
        body: Mapping[str, Any] | None = None,
        avatar: tuple[str, bytes] | None = None,
    ) -> Any:
        headers = {"api_access_token": token, "Accept": "application/json"}
        data: bytes | None = None
        if avatar is not None:
            boundary = uuid.uuid4().hex
            filename, content = avatar
            data = (
                (
                    f'--{boundary}\r\nContent-Disposition: form-data; name="avatar"; '
                    f'filename="{filename}"\r\nContent-Type: image/png\r\n\r\n'
                ).encode()
                + content
                + f"\r\n--{boundary}--\r\n".encode()
            )
            headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if not base.startswith(("http://", "https://")):
            raise StepError("CHATWOOT_URL is an http or https address")
        request = urllib.request.Request(  # noqa: S310 - scheme checked above
            base + path, data=data, method=method, headers=headers
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:  # noqa: S310
                raw = answer.read()
        except urllib.error.HTTPError as exc:
            raise StepError(f"Chatwoot answered {exc.code} to {method} {path}") from None
        except OSError as exc:
            raise StepError(f"Chatwoot could not be reached ({type(exc).__name__})") from None
        if not raw.strip():
            return None
        try:
            return json.loads(raw)
        except ValueError:
            raise StepError(f"Chatwoot answered {path} with something else") from None

    return call


class Broker:
    """The three operations over Chatwoot's API and a root-only secrets file."""

    def __init__(
        self,
        http: Http,
        *,
        account: int,
        bot_url: str,
        icons_dir: Path,
        secrets_file: Path,
    ) -> None:
        self._http = http
        self._account = account
        self._bot_url = bot_url
        self._icons = icons_dir
        self._secrets_file = secrets_file
        self._secrets_lock = threading.Lock()

    # ---- Chatwoot ---------------------------------------------------------------------

    def _path(self, tail: str) -> str:
        return f"/api/v1/accounts/{self._account}/{tail}"

    def _bot(self) -> dict[str, Any]:
        """The account's bot for this client's address; never made here."""
        bots = self._http("GET", self._path("agent_bots"), None, None)
        found = [
            bot
            for bot in bots or []
            if isinstance(bot, dict) and bot.get("outgoing_url") == self._bot_url
        ]
        if not found:
            raise StepError(
                "this account has no assistant bot at the client's address; "
                "the account seed makes it"
            )
        return dict(sorted(found, key=lambda bot: int(bot["id"]))[0])

    def _inboxes(self) -> list[dict[str, Any]]:
        answer = self._http("GET", self._path("inboxes"), None, None) or {}
        rows = answer.get("payload", []) if isinstance(answer, dict) else []
        return [row for row in rows if isinstance(row, dict) and "id" in row]

    def _attached(self, inbox: int, bot_id: int) -> bool:
        seen = self._http("GET", self._path(f"inboxes/{inbox}/agent_bot"), None, None)
        # Chatwoot wraps the answer as {"agent_bot": {...}}, null when none is attached.
        bot = seen.get("agent_bot") if isinstance(seen, dict) else None
        return isinstance(bot, dict) and bot.get("id") == bot_id

    def _listing(self, tail: str) -> list[dict[str, Any]]:
        """A Chatwoot list, whether it comes bare or under ``payload``."""
        answer = self._http("GET", self._path(tail), None, None)
        if isinstance(answer, dict):
            answer = answer.get("payload", [])
        return [row for row in answer or [] if isinstance(row, dict) and "id" in row]

    def _rules(self) -> list[dict[str, Any]]:
        """Every automation rule; Chatwoot answers the whole list in one payload."""
        return sorted(self._listing("automation_rules"), key=lambda row: int(row["id"]))

    @staticmethod
    def _route_labels(rule: Mapping[str, Any]) -> list[str]:
        """The route labels a rule matches a conversation by, when it fires on opening."""
        if not rule.get("active") or rule.get("event_name") != "conversation_opened":
            return []
        found: list[str] = []
        for condition in rule.get("conditions") or []:
            if (
                isinstance(condition, dict)
                and condition.get("attribute_key") == "labels"
                and condition.get("filter_operator") == "equal_to"
            ):
                found.extend(
                    v
                    for v in condition.get("values") or []
                    if isinstance(v, str) and ROUTE_LABEL.fullmatch(v)
                )
        return found

    def routes(self) -> dict[str, Any]:
        """Who each route label goes to, and the teams and agents a new rule may name."""
        teams = [
            {"id": int(r["id"]), "name": str(r.get("name", ""))} for r in self._listing("teams")
        ]
        agents = [
            {"id": int(r["id"]), "name": str(r.get("name", ""))} for r in self._listing("agents")
        ]
        names = {
            "team": {t["id"]: t["name"] for t in teams},
            "agent": {a["id"]: a["name"] for a in agents},
        }
        routes: dict[str, dict[str, Any]] = {}
        for rule in self._rules():
            labels = self._route_labels(rule)
            for action in rule.get("actions") or []:
                kind = {"assign_team": "team", "assign_agent": "agent"}.get(
                    action.get("action_name") if isinstance(action, dict) else None
                )
                params = action.get("action_params") if kind else None
                target = params[0] if isinstance(params, list) and params else None
                if kind is None or isinstance(target, bool) or not isinstance(target, int | str):
                    continue
                try:
                    target_id = int(target)
                except ValueError:
                    continue
                for label in labels:
                    found = routes.setdefault(
                        label,
                        {
                            "kind": kind,
                            "id": target_id,
                            "name": names[kind].get(target_id, ""),
                            "rules": 0,
                        },
                    )
                    found["rules"] += 1
                break
        return {
            "routes": routes,
            "teams": teams,
            "agents": agents,
            "automation_path": f"/app/accounts/{self._account}/settings/automation/list",
        }

    def _require_assignable(self, agent: Mapping[str, Any]) -> None:
        """Refuse an agent Chatwoot's assign_agent action would assign nobody to.

        Chatwoot assigns only an administrator or a member of the conversation's
        inbox, and a rule that assigns nobody still silences the seeded rule.
        """
        row = next((r for r in self._listing("agents") if int(r["id"]) == int(agent["id"])), None)
        if row is None or row.get("role") == "administrator":
            return
        bot_id = int(self._bot()["id"])
        for inbox in self._inboxes():
            if not self._attached(int(inbox["id"]), bot_id):
                continue
            members = self._listing(f"inbox_members/{int(inbox['id'])}")
            if int(agent["id"]) not in {int(m["id"]) for m in members}:
                raise StepError(
                    f"{str(agent['name'])[:60]} is not in the inbox "
                    f"{str(inbox.get('name', ''))[:60]}, so a rule could not assign them; "
                    "add them to the inbox in Chatwoot first"
                )

    def _ensure_label(self, label: str) -> None:
        """Make the label an account label, so Chatwoot's Automation editor offers it."""
        if any(r.get("title") == label for r in self._listing("labels")):
            return
        self._http("POST", self._path("labels"), {"title": label, "show_on_sidebar": False}, None)

    def _route_rule(self, step: Mapping[str, Any]) -> None:
        label, name, kind = step.get("label"), step.get("name"), step.get("assignee_kind")
        if not isinstance(label, str) or not ROUTE_LABEL.fullmatch(label):
            raise StepError("that is not a route label")
        if not isinstance(name, str) or not name.strip():
            raise StepError("name the team or agent the hand-offs go to")
        if kind not in (None, "team", "agent"):
            raise StepError("a rule assigns to a team or an agent")
        seen = self.routes()
        if label in seen["routes"]:
            raise StepError(
                "a rule already assigns this row's hand-offs; change or remove it on "
                "Chatwoot's Automation page"
            )
        wanted = name.strip().casefold()
        matches = [
            ("team", row) for row in seen["teams"] if row["name"].strip().casefold() == wanted
        ] + [("agent", row) for row in seen["agents"] if row["name"].strip().casefold() == wanted]
        if kind:
            matches = [m for m in matches if m[0] == kind]
        if not matches:
            raise StepError(f"there is no team or agent called {name.strip()[:60]} in Chatwoot")
        if len(matches) > 1:
            raise StepError(
                f"more than one team or agent is called {name.strip()[:60]}; say which one it is"
            )
        chosen_kind, chosen = matches[0]
        if chosen_kind == "agent":
            self._require_assignable(chosen)
        self._ensure_label(label)
        self._http(
            "POST",
            self._path("automation_rules"),
            {
                "name": f"{RULE_PREFIX}{label}",
                "description": (
                    f"Assign a conversation inbox-core handed off ({label}) that nobody has "
                    f"to {chosen['name']}, so Chatwoot notifies them"
                ),
                "event_name": "conversation_opened",
                "active": True,
                "conditions": [
                    {
                        "attribute_key": "labels",
                        "filter_operator": "equal_to",
                        "values": [label],
                        "query_operator": "AND",
                    },
                    {
                        "attribute_key": "labels",
                        "filter_operator": "not_equal_to",
                        "values": [ASSIGNS_LABEL],
                        "query_operator": "AND",
                    },
                    {
                        "attribute_key": "assignee_id",
                        "filter_operator": "is_not_present",
                        "values": [],
                        "query_operator": None,
                    },
                ],
                "actions": [
                    {
                        "action_name": f"assign_{chosen_kind}",
                        "action_params": [chosen["id"]],
                    }
                ],
            },
            None,
        )
        if label not in self.routes()["routes"]:
            raise StepError("Chatwoot did not keep the new rule")

    # ---- secrets ----------------------------------------------------------------------

    def _stored(self) -> dict[str, str]:
        try:
            data = json.loads(self._secrets_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            raise StepError("the secret store could not be read") from None
        return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}

    def _store(self, values: Mapping[str, str]) -> None:
        folder = self._secrets_file.parent
        try:
            fd, name = tempfile.mkstemp(dir=folder, prefix=".step-secrets.")
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(dict(values), handle)
            os.chmod(name, 0o600)
            os.replace(name, self._secrets_file)
        except OSError:
            raise StepError("the secret store could not be written") from None

    # ---- operations -------------------------------------------------------------------

    def view(self) -> dict[str, Any]:
        """The bot, the inboxes and each secret's state; never a value."""
        bot = self._bot()
        rows = [
            {
                "id": int(row["id"]),
                "name": str(row.get("name", "")),
                "channel": str(row.get("channel_type", "")),
                "on": self._attached(int(row["id"]), int(bot["id"])),
            }
            for row in self._inboxes()
        ]
        stored = self._stored()
        return {
            "bot": {"name": str(bot.get("name", ""))},
            "inboxes": rows,
            "secrets": [
                {"name": name, "set": True, "last_four": value[-4:] if len(value) >= 8 else ""}
                for name, value in sorted(stored.items())
            ],
        }

    def secrets(self) -> dict[str, str]:
        """Every stored value."""
        return self._stored()

    def steps(self, steps: list[Any]) -> None:
        """Do each step in order; the first that fails stops the rest."""
        for step in steps:
            if not isinstance(step, dict):
                raise StepError("a step is not a step")
            kind = step.get("kind")
            try:
                if kind == "bot_profile":
                    self._bot_profile(step)
                elif kind == "bot_inbox":
                    self._bot_inbox(step)
                elif kind == "secret":
                    self._secret(step)
                elif kind == "route_rule":
                    self._route_rule(step)
                else:
                    raise StepError("an unknown step")
            except StepError as failed:
                failed.args = (str(failed), str(kind))
                raise

    def _bot_profile(self, step: Mapping[str, Any]) -> None:
        bot = self._bot()
        bot_id = int(bot["id"])
        name = step.get("name")
        if isinstance(name, str):
            if not name.strip() or len(name) > 40:
                raise StepError("the assistant's name is one to forty characters")
            self._http("PATCH", self._path(f"agent_bots/{bot_id}"), {"name": name}, None)
        icon = step.get("icon")
        if isinstance(icon, str):
            if icon == "":
                self._http("DELETE", self._path(f"agent_bots/{bot_id}/avatar"), None, None)
            else:
                if icon not in ICONS:
                    raise StepError(f"the icon is one of {', '.join(ICONS)}")
                file = self._icons / f"{icon}.png"
                try:
                    content = file.read_bytes()
                except OSError:
                    raise StepError(f"the icon {icon} is not on this host") from None
                self._http(
                    "PATCH", self._path(f"agent_bots/{bot_id}"), None, (f"{icon}.png", content)
                )
        after = self._bot()
        if int(after["id"]) != bot_id or (isinstance(name, str) and after.get("name") != name):
            raise StepError("Chatwoot did not keep the bot's new name")

    def _bot_inbox(self, step: Mapping[str, Any]) -> None:
        inbox, on = step.get("inbox"), step.get("on")
        if not isinstance(inbox, int) or isinstance(inbox, bool) or not isinstance(on, bool):
            raise StepError("an inbox step names an inbox and on or off")
        if inbox not in {int(row["id"]) for row in self._inboxes()}:
            raise StepError(f"inbox {inbox} is not in this account")
        bot_id = int(self._bot()["id"])
        self._http(
            "POST",
            self._path(f"inboxes/{inbox}/set_agent_bot"),
            {"agent_bot": bot_id if on else None},
            None,
        )
        if self._attached(inbox, bot_id) != on:
            raise StepError(
                f"Chatwoot did not {'attach' if on else 'detach'} the bot for inbox {inbox}"
            )

    def _secret(self, step: Mapping[str, Any]) -> None:
        name, value = step.get("name"), step.get("value")
        if not isinstance(name, str) or not SECRET_NAME.fullmatch(name) or RESERVED.match(name):
            raise StepError("that is not a name a secret may be kept under")
        if not isinstance(value, str) or not SECRET_VALUE.fullmatch(value):
            raise StepError(f"{name} must be one line of visible characters")
        with self._secrets_lock:
            current = self._stored()
            current[name] = value
            self._store(current)

    def handle(self, request: Any) -> dict[str, Any]:
        """One request to one answer; a failure carries its reason and never a value."""
        if not isinstance(request, dict):
            return {"ok": False, "error": "not a request"}
        try:
            op = request.get("op")
            if op == "view":
                return {"ok": True, "value": self.view()}
            if op == "routes":
                return {"ok": True, "value": self.routes()}
            if op == "secrets":
                return {"ok": True, "value": self.secrets()}
            if op == "steps" and isinstance(request.get("steps"), list):
                self.steps(request["steps"])
                return {"ok": True, "value": None}
            return {"ok": False, "error": "an operation this broker does not have"}
        except StepError as failed:
            answer: dict[str, Any] = {"ok": False, "error": str(failed.args[0])}
            if len(failed.args) > 1:
                answer["step"] = failed.args[1]
            return answer
        except (KeyError, TypeError, ValueError):
            return {
                "ok": False,
                "error": "Chatwoot answered with something this broker cannot read",
            }


def make_server(broker: Broker, socket_path: str, uid: int) -> socketserver.UnixStreamServer:
    """A server that answers one request per connection."""

    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            line = self.rfile.readline(MAX_REQUEST + 1)
            try:
                request = json.loads(line) if 0 < len(line) <= MAX_REQUEST else None
            except ValueError:
                request = None
            self.wfile.write(json.dumps(broker.handle(request)).encode() + b"\n")

    path = Path(socket_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    server = socketserver.ThreadingUnixStreamServer(socket_path, Handler)
    os.chmod(socket_path, 0o600)
    if os.geteuid() == 0:
        os.chown(socket_path, uid, -1)
    return server


def serve(broker: Broker, socket_path: str, uid: int) -> None:
    """Answer until stopped."""
    with make_server(broker, socket_path, uid) as server:
        server.serve_forever()


def main(argv: list[str]) -> int:
    """``serve``, configured from the environment."""
    if argv != ["serve"]:
        print(__doc__)
        return 2
    try:
        env = os.environ
        state = Path(env.get("STATE_DIR", "/var/lib/inbox-core/steps"))
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        broker = Broker(
            chatwoot_http(env["CHATWOOT_URL"].rstrip("/"), env["CHATWOOT_ADMIN_TOKEN"]),
            account=int(env["CHATWOOT_ACCOUNT_ID"]),
            bot_url=env["BOT_URL"],
            icons_dir=Path(env.get("ICONS_DIR", "/opt/inbox-core/deploy/chatwoot/agent_icons")),
            secrets_file=state / "step-secrets.json",
        )
        serve(
            broker,
            env.get("SOCKET", "/run/inbox-core/steps.sock"),
            int(env.get("SOCKET_UID", "10001")),
        )
    except KeyError as missing:
        print(f"step_broker.py: {missing.args[0]} is not set", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
