"""Talking to the demo bundle started by ``deploy/demo/demo.sh up``.

Everything a visitor or the owner does goes through the bundle's reverse
proxy, at the origins demo.sh wrote to its gitignored ``.local/bundle.env``:
the widget's own API on the chat host, the draft tab on the bot host. Only the
checks of what is stored and logged reach inside, through ``docker compose``.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy" / "demo"
LOCAL = DEPLOY / ".local"
DEFAULT_PROJECT = "inboxcore-demo"


def read_env(name: str) -> dict[str, str]:
    values = {}
    for line in (LOCAL / name).read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            values[key] = value
    return values


def project() -> str:
    """The compose project demo.sh brought the bundle up as (``DEMO_PROJECT``)."""
    return read_env("bundle.env").get("DEMO_PROJECT") or DEFAULT_PROJECT


def compose(*args: str, timeout: float = 180) -> str:
    done = subprocess.run(  # noqa: S603 - the bundle's own project
        [  # noqa: S607
            "docker",
            "compose",
            "-p",
            project(),
            "-f",
            str(DEPLOY / "compose.yaml"),
            "--env-file",
            str(LOCAL / "bundle.env"),
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
    )
    return done.stdout


# What the bundle was brought up with, which demo.sh takes from its environment:
# its project and ports, and the raised limits (seed rewrites bundle.env).
STACK_SETTINGS = (
    "DEMO_PROJECT",
    "DEMO_HTTP_BIND",
    "DEMO_HTTPS_BIND",
    "DEMO_RATE_MESSAGES_PER_MINUTE",
    "DEMO_RATE_MESSAGES_BURST",
    "DEMO_RATE_CONTACTS_PER_HOUR",
    "DEMO_RATE_CONTACTS_BURST",
)


def run_demo(
    *args: str, timeout: float = 300, check: bool = True, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """``demo.sh`` for the project and ports the bundle was brought up with, and ``env``."""
    settings = read_env("bundle.env")
    chosen = {name: settings[name] for name in STACK_SETTINGS}
    return subprocess.run(  # noqa: S603 - our own script
        [str(DEPLOY / "demo.sh"), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=check,
        env={**os.environ, **chosen, **(env or {})},
    )


def demo(*args: str, timeout: float = 300) -> str:
    return run_demo(*args, timeout=timeout).stdout


def refill_message_limit(bundle: dict[str, str]) -> None:
    """Wait until the proxy's per-address message bucket is full again.

    Every test posts from this one address, so a test that needs the whole
    burst (or must not be refused) waits for the bucket the earlier tests
    drained to refill, instead of depending on how fast they ran.
    """
    per_minute = int(bundle["DEMO_RATE_MESSAGES_PER_MINUTE"])
    burst = int(bundle["DEMO_RATE_MESSAGES_BURST"])
    time.sleep(burst * 60 / per_minute + 1)


def rails(ruby: str) -> str:
    return compose("exec", "-T", "rails", "bundle", "exec", "rails", "runner", ruby, timeout=240)


SERVICE_PYTHON = "/app/.venv/bin/python"
"""The service image's Python, as deploy/demo/smoke.py runs it."""

SETTINGS_TABLE = """
import json, os, sys
from sqlalchemy import create_engine
from inbox_core.settings_versions import SqlAlchemySettingsVersions
versions = SqlAlchemySettingsVersions(create_engine(os.environ["INBOX_CORE_DATABASE_URL"]))
current = versions.current()
mapping = dict(current.mapping)
print(json.dumps(mapping.get(sys.argv[1])))
if len(sys.argv) > 2:
    mapping[sys.argv[1]] = json.loads(sys.argv[2])
    versions.save(mapping, base=current.number, author="e2e", note=sys.argv[3], source="console")
"""


def settings_table(name: str) -> Any:
    """One table, such as ``delivery``, of the newest settings version the service has."""
    return json.loads(
        compose("exec", "-T", "inbox-core", SERVICE_PYTHON, "-c", SETTINGS_TABLE, name)
        .strip()
        .splitlines()[-1]
    )


def save_settings_table(name: str, value: Any, note: str) -> Any:
    """Save the settings with table ``name`` set to ``value`` as the newest version; the old table.

    The service runs the newest version from its next message on, so a test that needs
    other settings gives it another version and saves the old table again afterwards.
    This saves the version as the console would, without the console's golden-set run:
    putting back a mode that sends would otherwise wait for one.
    """
    out = compose(
        "exec",
        "-T",
        "inbox-core",
        SERVICE_PYTHON,
        "-c",
        SETTINGS_TABLE,
        name,
        json.dumps(value),
        note,
    )
    return json.loads(out.strip().splitlines()[-1])


def until[T](check: Callable[[], T | None], *, timeout: float = 45, every: float = 0.5) -> T:
    deadline = time.monotonic() + timeout
    while True:
        found = check()
        if found:
            return found
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting")
        time.sleep(every)


def quiet_for(check: Callable[[], bool], seconds: float) -> None:
    """Assert ``check`` stays false for ``seconds``."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        assert not check()
        time.sleep(0.5)


def unique(phrase: str) -> str:
    """A phrase no one else will write, so it can be searched for in logs."""
    return f"{phrase} {uuid.uuid4().hex[:10]}"


@dataclass
class Visitor:
    """One visitor in the website widget, through the proxy and the widget's own API.

    ``name`` names the visitor's contact with their first message; none by default.
    """

    chat: str
    website_token: str
    token: str = ""
    conversation_id: int | None = None
    said: list[str] = field(default_factory=list)
    name: str = ""

    def __post_init__(self) -> None:
        config = httpx.post(
            f"{self.chat}/api/v1/widget/config", params={"website_token": self.website_token}
        )
        config.raise_for_status()
        self.token = config.json()["website_channel_config"]["auth_token"]

    def post(self, text: str) -> httpx.Response:
        """Post one message and return the response, whatever its status."""
        self.said.append(text)
        stamp = time.strftime("%a %b %d %Y")
        params = {"website_token": self.website_token}
        headers = {"X-Auth-Token": self.token}
        if self.conversation_id is None:
            response = httpx.post(
                f"{self.chat}/api/v1/widget/conversations",
                params=params,
                headers=headers,
                json={
                    "message": {"content": text, "timestamp": stamp},
                    **({"contact": {"name": self.name}} if self.name else {}),
                },
                timeout=20,
            )
            if response.status_code == 200:
                self.conversation_id = int(response.json()["id"])
            return response
        return httpx.post(
            f"{self.chat}/api/v1/widget/messages",
            params=params,
            headers=headers,
            json={"message": {"content": text, "timestamp": stamp}},
            timeout=20,
        )

    def say(self, text: str) -> None:
        self.post(text).raise_for_status()

    def _messages(self) -> list[dict[str, Any]]:
        response = httpx.get(
            f"{self.chat}/api/v1/widget/messages",
            params={"website_token": self.website_token},
            headers={"X-Auth-Token": self.token},
            timeout=20,
        )
        response.raise_for_status()
        found = response.json()
        messages: list[dict[str, Any]] = (
            found if isinstance(found, list) else found.get("payload", [])
        )
        return messages

    def end_conversation(self) -> None:
        """Press "End conversation" in the widget: Chatwoot resolves the conversation."""
        response = httpx.get(
            f"{self.chat}/api/v1/widget/conversations/toggle_status",
            params={"website_token": self.website_token},
            headers={"X-Auth-Token": self.token},
            timeout=20,
        )
        response.raise_for_status()

    def everything(self) -> list[str]:
        """Every message the visitor's widget can read, whoever wrote it."""
        return [str(m.get("content") or "") for m in self._messages()]

    def replies(self) -> list[str]:
        """What the visitor sees from the shop: outgoing, public messages."""
        return [
            str(m.get("content") or "")
            for m in self._messages()
            if m.get("message_type") == 1 and not m.get("private")
        ]


class Owner:
    """Chatwoot's application API with the owner's (the administrator's) token."""

    def __init__(self, chat: str, token: str, account_id: int) -> None:
        self.base = f"{chat}/api/v1/accounts/{account_id}"
        self.token = token

    def call(self, method: str, path: str, body: Any = None) -> httpx.Response:
        return httpx.request(
            method,
            f"{self.base}{path}",
            headers={"api_access_token": self.token},
            json=body,
            timeout=20,
        )

    def conversation(self, conversation_id: int) -> dict[str, Any]:
        response = self.call("GET", f"/conversations/{conversation_id}")
        response.raise_for_status()
        found: dict[str, Any] = response.json()
        return found

    def reply(self, conversation_id: int, text: str) -> None:
        """Answer the visitor from the dashboard, as a person."""
        response = self.call(
            "POST",
            f"/conversations/{conversation_id}/messages",
            {"content": text, "message_type": "outgoing", "private": False},
        )
        response.raise_for_status()

    def notes(self, conversation_id: int) -> list[str]:
        response = self.call("GET", f"/conversations/{conversation_id}/messages")
        response.raise_for_status()
        return [str(m["content"]) for m in response.json()["payload"] if m["private"]]


def service_log() -> list[str]:
    """The inbox-core service's log lines."""
    return compose("logs", "--no-color", "--no-log-prefix", "inbox-core").splitlines()


AUDIT_PATH = "/data/audit/audit.jsonl"
"""Where demo.sh has the service keep its audit records, on its data volume."""


def audit_lines() -> list[str]:
    """Every line of the service's audit file."""
    found = compose(
        "exec", "-T", "inbox-core", "sh", "-c", f"if [ -f {AUDIT_PATH} ]; then cat {AUDIT_PATH}; fi"
    )
    return [line for line in found.splitlines() if line.strip()]


def audit_for(conversation_id: int) -> list[dict[str, Any]]:
    """The service's audit records for one conversation, from its file."""
    records = []
    for line in audit_lines():
        record = json.loads(line)
        if record["thread_key"] == str(conversation_id):
            records.append(record)
    return records
