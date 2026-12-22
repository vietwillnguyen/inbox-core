#!/usr/bin/env python3
"""The host's side of the console's model changes, over AWS Systems Manager Parameter Store.

Runs as root on the instance, with the instance role, and uses only the
standard library and the AWS CLI. Four commands:

  ssm-settings.py serve            the settings broker: a Unix socket the inbox-core
                                   service container reaches, one JSON line each way
  ssm-settings.py request-id       the id of the console's change request, or nothing
  ssm-settings.py restore          put the values from before that request back
  ssm-settings.py result ID OUTCOME
                                   tell the console how the request ended (applied,
                                   reverted, revert-failed or failed)

The broker answers for six parameters under one prefix and nothing else, so the
service holds no cloud credentials and the other containers on the instance
cannot reach the role: the instance's metadata service stays closed to them.
The service may read all six and write five; only this host writes the result,
so the console cannot report a change as applied that the host did not apply.
A parameter's type follows its name here, never the caller's say-so.

Configuration: /etc/inbox-core/ssm-settings.conf (INBOX_CORE_SSM_SETTINGS_CONF
overrides), KEY=value lines: AWS_REGION, PARAMETER_PREFIX such as /inbox-core/demo,
SOCKET (default /run/inbox-core/settings.sock) and SOCKET_UID, the user the
service container runs as (default 10001). AWS_COMMAND (default aws) names the
AWS CLI. Values go to the CLI on its standard input, never on a command line.
"""

from __future__ import annotations

import json
import os
import re
import socketserver
import subprocess
import sys
from datetime import UTC, datetime
from typing import Any

READ = (
    "models",
    "gemini-api-key",
    "openrouter-api-key",
    "model-keys",
    "model-change",
    "model-change-result",
)
WRITE = ("models", "gemini-api-key", "openrouter-api-key", "model-keys", "model-change")
SECURE = ("gemini-api-key", "openrouter-api-key", "model-change")
KEY = {"gemini": "gemini-api-key", "openrouter": "openrouter-api-key"}
ROUTES = ("gemini", "openrouter", "stand-in")
OUTCOMES = ("applied", "reverted", "revert-failed", "failed")
MAX_VALUE = 4096
MAX_REQUEST = 16384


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
    """Parameter Store through the AWS CLI."""

    def __init__(self, prefix: str, region: str, command: str = "aws") -> None:
        self.prefix = prefix.rstrip("/")
        self.region = region
        self.command = command

    def get(self, name: str) -> str | None:
        """The decrypted value, or None when the parameter does not exist."""
        done = subprocess.run(  # noqa: S603 - fixed aws subcommand, the value goes by stdin or a path
            [self.command, "ssm", "get-parameter", "--region", self.region, "--name",
             f"{self.prefix}/{name}", "--with-decryption", "--query", "Parameter.Value",
             "--output", "text"],
            capture_output=True, text=True, check=False, timeout=30,
        )  # fmt: skip
        if done.returncode != 0:
            if "ParameterNotFound" in done.stderr:
                return None
            raise RuntimeError(f"get {name} failed")
        return done.stdout.rstrip("\n")

    def put(self, name: str, value: str) -> None:
        """Overwrite the parameter, encrypted when its name says so."""
        body = json.dumps(
            {
                "Name": f"{self.prefix}/{name}",
                "Value": value,
                "Type": "SecureString" if name in SECURE else "String",
                "Overwrite": True,
            }
        )
        done = subprocess.run(  # noqa: S603 - fixed aws subcommand, the value goes by stdin or a path
            [self.command, "ssm", "put-parameter", "--region", self.region,
             "--cli-input-json", "file:///dev/stdin"],
            input=body, capture_output=True, text=True, check=False, timeout=30,
        )  # fmt: skip
        if done.returncode != 0:
            raise RuntimeError(f"put {name} failed")


def valid(name: str, value: object) -> bool:
    """Whether ``value`` may be written to ``name``: a shape check, not trust."""
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_VALUE:
        return False
    if name == "models":
        routes = value.split(",")
        return all(r in ROUTES for r in routes) and len(set(routes)) == len(routes)
    if name in ("gemini-api-key", "openrouter-api-key"):
        return re.fullmatch(r"[\x21-\x7e]{8,512}", value) is not None
    return True  # model-keys and model-change are JSON the service writes; read back as data


def answer(store: Store, request: object) -> dict[str, Any]:
    """The broker's reply to one request."""
    if not isinstance(request, dict):
        return {"ok": False, "error": "bad request"}
    op, name = request.get("op"), request.get("name")
    try:
        if op == "get" and name in READ:
            return {"ok": True, "value": store.get(str(name))}
        if op == "put" and name in WRITE and valid(str(name), request.get("value")):
            store.put(str(name), str(request["value"]))
            return {"ok": True}
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return {"ok": False, "error": "the secret store failed"}
    return {"ok": False, "error": "not allowed"}


def serve(conf: dict[str, str], store: Store) -> None:
    """Listen on the socket until stopped."""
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
    with socketserver.ThreadingUnixStreamServer(path, Handler) as server:
        os.chown(path, uid, -1)
        os.chmod(path, 0o600)  # only the service's user, and root
        server.serve_forever()


def request_of(store: Store) -> dict[str, Any]:
    """The console's change request, or an empty one."""
    raw = store.get("model-change")
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def restore(store: Store) -> None:
    """Put back what the request replaced: the route order, or one key and the tiers."""
    request = request_of(store)
    previous = request.get("previous")
    if not isinstance(previous, dict):
        return
    if request.get("kind") == "order" and isinstance(previous.get("models"), str):
        store.put("models", previous["models"])
    if request.get("kind") == "key" and request.get("route") in KEY:
        old = previous.get("key")
        if isinstance(old, str) and valid(KEY[str(request["route"])], old):
            store.put(KEY[str(request["route"])], old)
        if isinstance(previous.get("tiers"), str) and previous["tiers"]:
            store.put("model-keys", previous["tiers"])


def main(argv: list[str]) -> int:
    """Run one command."""
    conf = load_conf(
        os.environ.get("INBOX_CORE_SSM_SETTINGS_CONF", "/etc/inbox-core/ssm-settings.conf")
    )
    store = Store(
        conf["PARAMETER_PREFIX"], conf["AWS_REGION"], os.environ.get("AWS_COMMAND", "aws")
    )
    command = argv[0] if argv else ""
    if command == "serve" and len(argv) == 1:
        serve(conf, store)
        return 0
    if command == "request-id" and len(argv) == 1:
        ident = request_of(store).get("id")
        print(ident if isinstance(ident, str) and re.fullmatch(r"[0-9a-f]{16}", ident) else "")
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
        store_result(store, body)
        return 0
    print(
        "usage: ssm-settings.py serve | request-id | restore | result ID OUTCOME", file=sys.stderr
    )
    return 2


def store_result(store: Store, body: dict[str, str]) -> None:
    """Write the result, which no caller of the broker can."""
    store.put("model-change-result", json.dumps(body, sort_keys=True))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
