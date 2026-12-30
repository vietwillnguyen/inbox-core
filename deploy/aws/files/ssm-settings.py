#!/usr/bin/env python3
"""The host's side of the console's model changes, over AWS Systems Manager Parameter Store.

Runs as root on the instance, with the instance role, and uses only the
standard library and the AWS CLI. Commands:

  ssm-settings.py serve            the settings broker: a Unix socket the inbox-core
                                   service container reaches, one JSON line each way
  ssm-settings.py request-id       the id of the console's change request, or nothing
  ssm-settings.py restore          put the values from before that request back
  ssm-settings.py result ID OUTCOME
                                   tell the console how the request ended (applied,
                                   reverted, revert-failed or failed)

Three parameters live in Parameter Store: the route order and the Gemini and
OpenRouter keys, and the instance role may write exactly those. The tiers, the
change request, its result and the values from before the change are small
files in STATE_DIR, readable by root only. The service never receives a key:
the broker answers a read with whether each key is set, its last four
characters and what OpenRouter says about its credit, and keeps the key
from before a change itself, so a failed check can put it back. Only this host
writes the result, so the console cannot report a change as applied that the
host did not apply. A parameter's type follows its name here, never the
caller's say-so.

Configuration: /etc/inbox-core/ssm-settings.conf (INBOX_CORE_SSM_SETTINGS_CONF
overrides), KEY=value lines: AWS_REGION, PARAMETER_PREFIX such as /inbox-core/demo,
MODELS_PARAMETER, GEMINI_PARAMETER and OPENROUTER_PARAMETER (the names under the
prefix; Terraform's models_parameter and the optional_secret_parameters entries),
STATE_DIR (default /var/lib/inbox-core/settings), SOCKET (default
/run/inbox-core/settings.sock) and SOCKET_UID, the user the service container
runs as (default 10001). AWS_COMMAND (default aws) names the AWS CLI. A value
goes to the CLI in a root-only request file in STATE_DIR, removed as soon as the
CLI returns, never on its command line.
"""

from __future__ import annotations

import json
import os
import re
import socketserver
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROUTES = ("gemini", "openrouter", "stand-in")
KEY_ROUTES = ("gemini", "openrouter")
KEY_NAMES = {"gemini": "gemini-api-key", "openrouter": "openrouter-api-key"}
STORE_NAMES = ("models", "gemini-api-key", "openrouter-api-key")
FILE_NAMES = ("model-keys", "model-change")
WRITE = STORE_NAMES + FILE_NAMES
UNSET = "REPLACE_ME"
OUTCOMES = ("applied", "reverted", "revert-failed", "failed")
MAX_VALUE = 4096
MAX_REQUEST = 16384
SSM_NAME = {
    "models": "MODELS_PARAMETER",
    "gemini-api-key": "GEMINI_PARAMETER",
    "openrouter-api-key": "OPENROUTER_PARAMETER",
}
DEFAULT_PARAMETER = {
    "models": "models",
    "gemini-api-key": "gemini-api-key",
    "openrouter-api-key": "openrouter-api-key",
}


def load_conf(path: str) -> dict[str, str]:
    """KEY=value lines; blank lines and comments are skipped."""
    conf: dict[str, str] = {}
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                conf[key.strip()] = value.strip().strip("\"'")
    return conf


class Store:
    """The three Parameter Store parameters, through the AWS CLI, and the files beside them."""

    def __init__(self, conf: dict[str, str], command: str = "aws") -> None:
        self.prefix = conf["PARAMETER_PREFIX"].rstrip("/")
        self.region = conf["AWS_REGION"]
        self.command = command
        self.parameter = {
            name: conf.get(SSM_NAME[name], DEFAULT_PARAMETER[name]) for name in STORE_NAMES
        }
        self.state = Path(conf.get("STATE_DIR", "/var/lib/inbox-core/settings"))

    def _aws(self, *args: str) -> str:
        done = subprocess.run(  # noqa: S603 - fixed aws subcommand; no value in its arguments
            [self.command, "ssm", args[0], "--region", self.region, *args[1:]],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False, timeout=30,
        )  # fmt: skip
        if done.returncode != 0:
            raise RuntimeError("the secret store failed")
        return done.stdout

    def get_all(self) -> dict[str, str | None]:
        """Every parameter's decrypted value in one call; None for one that does not exist."""
        names = [f"{self.prefix}/{self.parameter[n]}" for n in STORE_NAMES]
        out = self._aws(
            "get-parameters", "--with-decryption", "--output", "json", "--names", *names
        )
        found = {p["Name"]: p["Value"] for p in json.loads(out).get("Parameters", [])}
        return {n: found.get(f"{self.prefix}/{self.parameter[n]}") for n in STORE_NAMES}

    def put(self, name: str, value: str) -> None:
        """Overwrite a parameter, encrypted when it is a key."""
        body = json.dumps(
            {
                "Name": f"{self.prefix}/{self.parameter[name]}",
                "Value": value,
                "Type": "String" if name == "models" else "SecureString",
                "Overwrite": True,
            }
        )
        # The AWS CLI cannot read --cli-input-json from a pipe: file:///dev/stdin
        # fails with "Invalid JSON received" (docs/aws.md, step 6). The request goes in
        # a mode-600 file in the root-only state directory, which already keeps the
        # values from before a change, and is removed whatever the CLI answers.
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, request = tempfile.mkstemp(prefix=".put-", suffix=".json", dir=self.state)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(body)
            self._aws("put-parameter", "--cli-input-json", f"file://{request}")
        finally:
            os.unlink(request)

    def read_file(self, name: str) -> str | None:
        """A state file's text, or None when there is none."""
        try:
            return (self.state / name).read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    def write_file(self, name: str, value: str | None) -> None:
        """Replace a state file whole, root-only; None removes it."""
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = self.state / name
        if value is None:
            target.unlink(missing_ok=True)
            return
        temporary = target.with_name(f".{name}.tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(value)
        os.replace(temporary, target)

    def get(self, name: str) -> str | None:
        """One of the five values the console changes, from wherever it lives."""
        return self.get_all()[name] if name in STORE_NAMES else self.read_file(name)

    def set(self, name: str, value: str | None) -> None:
        """Write one of them; None is only for a file."""
        if name in STORE_NAMES:
            if value is None:
                raise ValueError(name)
            self.put(name, value)
        else:
            self.write_file(name, value)

    def previous(self) -> dict[str, str | None]:
        """What each changed value was before the current change began.

        While a change is being written they are in ``previous``; once its request
        is stored they travel with the request, which only this host reads whole.
        """
        held = json_object(self.read_file("previous"))
        if held:
            return held
        request = json_object(self.read_file("model-change")) or {}
        saved = request.get("previous")
        return saved if isinstance(saved, dict) else {}

    def remember(self, name: str) -> None:
        """Keep the value before the first write of a change; later writes keep it."""
        before = self.previous()
        if name not in before:
            before[name] = self.get(name)
            self.write_file("previous", json.dumps(before, sort_keys=True))


def json_object(value: object) -> dict[str, Any] | None:
    """``value`` parsed when it is a JSON object, else None."""
    try:
        data = json.loads(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def valid(name: str, value: object) -> bool:
    """Whether ``value`` may be written to ``name``: a shape check, not trust."""
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_VALUE:
        return False
    if name == "models":
        routes = value.split(",")
        return all(r in ROUTES for r in routes) and len(set(routes)) == len(routes)
    if name in ("gemini-api-key", "openrouter-api-key"):
        return re.fullmatch(r"[\x21-\x7e]{8,512}", value) is not None
    if name == "model-keys":
        tiers = json_object(value)
        return tiers is not None and all(r in KEY_ROUTES for r in tiers)
    request = json_object(value)
    ident = request.get("id") if request else None
    return isinstance(ident, str) and re.fullmatch(r"[0-9a-f]{16}", ident) is not None


def set_key(value: str | None) -> bool:
    """Whether a stored key value is a real one."""
    return bool(value and value.strip() and not value.startswith(UNSET))


def credit_of(key: str) -> dict[str, Any]:
    """What OpenRouter says about a key's allowance; empty when it says nothing."""
    ask = urllib.request.Request(
        "https://openrouter.ai/api/v1/key", headers={"Authorization": f"Bearer {key}"}
    )
    try:
        with urllib.request.urlopen(ask, timeout=5) as response:  # noqa: S310
            data = json.load(response)["data"]
    except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError):
        return {}
    left = data.get("limit_remaining")
    shown = (
        f"{float(left):.2f} US dollars left"
        if isinstance(left, int | float) and not isinstance(left, bool)
        else "no limit set"
    )
    free = data.get("is_free_tier")
    return {"free_tier": free if isinstance(free, bool) else None, "remaining": shown}


def shown_request(store: Store) -> str | None:
    """The change request as the console may read it: without the values it replaced."""
    request = json_object(store.read_file("model-change"))
    if request is None:
        return None
    request.pop("previous", None)
    return json.dumps(request, sort_keys=True)


def view(store: Store) -> dict[str, Any]:
    """Everything the console shows from the store, in one read and with no key in it."""
    values = store.get_all()
    keys: dict[str, Any] = {}
    for route in KEY_ROUTES:
        key = values[KEY_NAMES[route]]
        has = set_key(key)
        keys[route] = {"present": has, "last_four": key[-4:] if has and len(key or "") >= 8 else ""}
        if has and route == "openrouter" and key:
            keys[route].update(credit_of(key))
    return {
        "models": values["models"],
        "keys": keys,
        "tiers": store.read_file("model-keys"),
        "request": shown_request(store),
        "result": store.read_file("model-change-result"),
    }


def answer(store: Store, request: object) -> dict[str, Any]:
    """The broker's reply to one request."""
    if not isinstance(request, dict):
        return {"ok": False, "error": "bad request"}
    op, name = request.get("op"), request.get("name")
    try:
        if op == "view":
            return {"ok": True, "value": view(store)}
        if op == "put" and name in WRITE and valid(str(name), request.get("value")):
            if name == "model-change":
                body = json_object(request["value"]) or {}
                body["previous"] = store.previous()
                store.write_file(name, json.dumps(body, sort_keys=True))
                store.write_file("previous", None)
            else:
                store.remember(str(name))
                store.set(str(name), str(request["value"]))
            return {"ok": True}
        if op == "abandon":
            restore(store)
            store.write_file("previous", None)
            return {"ok": True}
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError):
        return {"ok": False, "error": "the secret store failed"}
    return {"ok": False, "error": "not allowed"}


def make_server(conf: dict[str, str], store: Store) -> socketserver.ThreadingUnixStreamServer:
    """The broker's server, already listening, so a connection made once it returns is taken."""
    path = conf.get("SOCKET", "/run/inbox-core/settings.sock")
    uid = int(conf.get("SOCKET_UID", "10001"))

    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            line = self.rfile.readline(MAX_REQUEST + 1)
            try:
                if len(line) > MAX_REQUEST:
                    raise ValueError
                reply = answer(store, json.loads(line))
            except ValueError:
                reply = {"ok": False, "error": "bad request"}
            self.wfile.write(json.dumps(reply).encode() + b"\n")

    if os.path.exists(path):
        os.unlink(path)
    os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
    # bind() creates the socket with the umask's bits, so a umask of 0o177 makes it 0600
    # from the first instant instead of briefly wider before a chmod.
    previous_umask = os.umask(0o177)
    try:
        server = socketserver.ThreadingUnixStreamServer(path, Handler)
    finally:
        os.umask(previous_umask)
    try:
        os.chown(path, uid, -1)  # only the service's user, and root, can connect
    except OSError:
        server.server_close()
        raise
    return server


def serve(conf: dict[str, str], store: Store) -> None:
    """Listen on the socket until stopped."""
    with make_server(conf, store) as server:
        server.serve_forever()


def request_id(store: Store) -> str:
    """The console's change request id, or an empty string."""
    ident = (json_object(store.read_file("model-change")) or {}).get("id")
    return ident if isinstance(ident, str) and re.fullmatch(r"[0-9a-f]{16}", ident) else ""


def restore(store: Store) -> None:
    """Put back every value the current change replaced; a value that was not set stays unset."""
    failed = False
    for name, old in store.previous().items():
        if name not in (*STORE_NAMES, "model-keys"):
            continue
        if old is None:
            if name in KEY_NAMES.values():
                store.put(name, UNSET)  # fetch-ssm-secrets.sh treats this as no key
            elif name == "model-keys":
                store.write_file(name, None)
            continue
        if valid(name, old) or (name in KEY_NAMES.values() and old.startswith(UNSET)):
            store.set(name, old)
        else:
            failed = True
    if failed:
        raise RuntimeError("a value could not be put back")


def main(argv: list[str]) -> int:
    """Run one command."""
    conf = load_conf(
        os.environ.get("INBOX_CORE_SSM_SETTINGS_CONF", "/etc/inbox-core/ssm-settings.conf")
    )
    store = Store(conf, os.environ.get("AWS_COMMAND", "aws"))
    command = argv[0] if argv else ""
    if command == "serve" and len(argv) == 1:
        serve(conf, store)
        return 0
    if command == "request-id" and len(argv) == 1:
        print(request_id(store))
        return 0
    if command == "restore" and len(argv) == 1:
        restore(store)
        return 0
    if command == "result" and len(argv) == 3 and argv[2] in OUTCOMES:
        body = {
            "id": argv[1],
            "outcome": argv[2],
            "at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        store.write_file("model-change-result", json.dumps(body, sort_keys=True))
        done = json_object(store.read_file("model-change")) or {}
        done.pop("previous", None)  # nothing is left to put back
        store.write_file("model-change", json.dumps(done, sort_keys=True))
        store.write_file("previous", None)
        return 0
    print(
        "usage: ssm-settings.py serve | request-id | restore | result ID OUTCOME", file=sys.stderr
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
