"""Smoke test for a running demo bundle: every public route, and each known question everywhere.

    ./deploy/demo/demo.sh smoke

Standard library only, so it runs on the server without installing anything.
It asks each question on the website chat, as a new visitor through the
widget's own API, and on every Messenger, Instagram and WhatsApp inbox connected
in Chatwoot, as a webhook signed with the Meta app secret the way Meta sends one.
For each it waits for the service's audit record (read from its file on the
service's data volume, /data/audit/audit.jsonl), checks what the visitor got
against it, checks through Chatwoot's API that the conversation is in the
right inbox with the question and the replies, and then deletes the
conversation and its contact, so no check is left in the owner's dashboard.
It then checks that what must not be public is not.
Exit code 0 means every check passed. It prints no message text but its own.

The questions are the client's own: the ``[smoke]`` table of its client.toml
(--client-toml) names one (``question`` and ``answer_contains``) and may name
more (each ``[[smoke.questions]]`` entry, with the same two keys), each with
the phrases a correct answer contains. Each question is its own conversation,
from its own new visitor or sender, on every channel, so one more question
costs one more conversation per channel: one model call each, and a few
seconds while the service answers (at most --timeout for each wait). Then, in
auto mode, each channel must get an answer containing every phrase (ignoring
case, accents and spacing), naming no knowledge source, with the audit record
keeping its sources; in draft mode the answer must be held for a person with
its sources, reaching nobody yet. A client with no ``[smoke]`` table is asked
"What does your organisation do?", and each channel need only get a reply
exactly when the audit record says one was sent (an answer, or the holding
message of a hand-off), naming no source. With more than one question, each
check names the channel and the question's number, such as "website,
question 2".

A hand-off passes that way even when no model route answered, as when every
route's key is wrong: the service hands every message to a person, so nobody
gets a wrong answer. ``--models``, the gate of a model change
(``inbox-core-deploy reload-models`` and the console's changes), also needs
each channel's audit record to name the model that classified the message.
The service records ``unavailable`` when every route failed, and no model at
all for a message a guard or the identity answer took first; either fails.
Without it, as in a deploy's gate and the daily check, a model outage fails
only a client whose [smoke] table needs an answer, so it never rolls a deploy
back.

The mode is each inbox's own: the delivery mode may differ by channel and by
inbox (DEMO_MODE, DEMO_MODE_CHANNELS and DEMO_MODE_INBOXES, then the
client's [delivery]), so the running service is asked what it gives each
inbox checked (``python -m inbox_core.chatwoot modes`` in its container), and
each audit record must say it was handled in that mode. If the service cannot
say, that fails, and the bundle's --mode (else the client's own [delivery]
mode) is expected instead. ``--show-modes`` prints the mode of each kind of
channel and of every inbox in Chatwoot, and checks nothing.

A Messenger or Instagram check comes from a sender id that starts with
"inbox-core-check-": Meta's ids are digits, so no real person has it, and
Chatwoot asks Meta nothing about it (deploy/chatwoot/check_traffic.rb): no
profile lookup, and the bot's replies stay in Chatwoot, unsent. A WhatsApp
check comes from a phone number in the range reserved for fiction (+1 202 555
0100 to 0199), whose profile name starts with the same prefix; the bot's
replies stay in Chatwoot, unsent. The website
check's visitor is named with the same prefix. A check's hand-off or held
draft sends no Apprise alert from the service, and is assigned to no one: not
by the service, nor by Chatwoot's automation rules or the inbox's
auto-assignment, so Chatwoot sends no assignment notification. Each of those
names (the visitor's, the sender id, the profile name) is made by the running
service (``python -m inbox_core.chatwoot check-name`` in its container), which
skips the send caps only for a name it made within the hour: a check cannot
use up the day's sends, while a visitor who types the prefix is capped like
anyone else.

The app secret comes from the environment, chosen as the seed configures Chatwoot
(FB_APP_SECRET for Messenger; for Instagram, INSTAGRAM_UNIFIED_APP_SECRET or
else FB_APP_SECRET with INSTAGRAM_CONFIGURATION_ID set, INSTAGRAM_APP_SECRET
without it; a WhatsApp inbox's own, which Chatwoot's inbox listing gives the
administrator), as does the dashboard's administrator token (CHATWOOT_ADMIN_TOKEN):
never an argument, which other processes can read.

An inbox that Chatwoot needs reconnected to Meta, or whose app secret is missing
(from the settings, or for WhatsApp from the inbox), is not the deployed code's
doing: it is a warning ("warn" line) that passes, unless --strict (the on-demand
and daily check), where it fails.

Every request carries the smoke test's own User-Agent. Cloudflare's Browser
Integrity Check refuses Python's default one (Python-urllib/3.x) with 403 and
its error 1010 before the request reaches the tunnel, which would fail every
check on the AWS demo while visitors are served. A failed check says why: the
HTTP status, and Cloudflare's error code when Cloudflare refused the request.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
import tomllib
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
OTHER_QUESTION = "What does your organisation do?"
"""Asked when the client's configuration names no [smoke] question."""
UNAVAILABLE = "unavailable"
"""An audit record's classifier when no model route answered (inbox_core.pipeline)."""
NO_MODEL = ("", "identity")
"""An audit record's classifier when no model was asked: a guard's hand-off, the identity answer."""
USER_AGENT = "inbox-core-smoke/1.0 (+https://github.com/vietwillnguyen/inbox-core)"
"""Sent on every request in place of Python's default, which Cloudflare refuses."""
CHECK_SENDER_PREFIX = "inbox-core-check-"
"""The start of every check's Meta sender id (deploy/chatwoot/check_traffic.rb)."""
FICTIONAL_NUMBER = "120255501"
"""A WhatsApp check's phone number up to its last two digits: +1 202 555 0100 to 0199 are
reserved for fiction, so no real customer has one (deploy/chatwoot/check_traffic.rb)."""
OUTGOING = 1
"""Chatwoot's message_type of a reply to the visitor."""


_getaddrinfo = socket.getaddrinfo


def _loopback_for_localhost(host: Any, *args: Any, **kwargs: Any) -> Any:
    """Resolve every ``*.localhost`` name to this machine (RFC 6761), as browsers do.

    The local bundle serves ``demo.localhost`` and its subdomains; not every
    system resolver answers for subdomains of ``localhost``.
    """
    if isinstance(host, str) and (host == "localhost" or host.endswith(".localhost")):
        host = "127.0.0.1"
    return _getaddrinfo(host, *args, **kwargs)


socket.getaddrinfo = _loopback_for_localhost


@dataclass(frozen=True)
class Reply:
    """One response: its status, its parsed JSON (or text), and its Server header."""

    status: int
    body: Any
    server: str = ""

    def why(self) -> str:
        """The status, and Cloudflare's error code when Cloudflare itself refused."""
        reason = f"HTTP {self.status}"
        if self.server.lower() == "cloudflare" and isinstance(self.body, str):
            code = re.search(r"error code:?\s*(\d{3,4})", self.body, re.IGNORECASE)
            if code:
                reason += f" from cloudflare, error {code.group(1)}"
        return reason


def fetch(
    method: str,
    url: str,
    body: Any = None,
    headers: dict[str, str] | None = None,
    *,
    raw: bytes | None = None,
) -> Reply:
    """One request, with the smoke test's own User-Agent; ``raw`` is sent as it is."""
    data = raw if raw is not None else json.dumps(body).encode() if body is not None else None
    connect_to = os.environ.get("SMOKE_CONNECT_TO", "")
    if connect_to:
        # Reach every public address through one local proxy, as the host's own
        # check does: the request still names the public host.
        parts = urllib.parse.urlsplit(url)
        headers = {"Host": parts.netloc, **(headers or {})}
        url = urllib.parse.urlunsplit(parts._replace(scheme="http", netloc=connect_to))
    request = urllib.request.Request(url, data=data, method=method)  # noqa: S310 - our own URLs
    request.add_header("User-Agent", USER_AGENT)
    request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
            text = response.read().decode()
            status = response.status
            server = response.headers.get("Server", "")
    except urllib.error.HTTPError as error:
        return Reply(
            error.code, error.read().decode(errors="replace"), error.headers.get("Server", "")
        )
    except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
        return Reply(0, str(getattr(error, "reason", error)))
    try:
        return Reply(status, json.loads(text), server)
    except json.JSONDecodeError:
        return Reply(status, text, server)


def check(name: str, ok: bool, why: str = "") -> bool:
    """Print one result line; a failure says why, when that is known."""
    print(f"{'ok  ' if ok else 'FAIL'} {name}{f' ({why})' if why and not ok else ''}")
    return ok


def warn(name: str, why: str, strict: bool) -> bool:
    """A problem the deployed code did not cause: a failure if ``strict``, else a warning."""
    if strict:
        return check(name, False, why)
    print(f"warn {name} ({why})")
    return True


def skip(name: str, why: str) -> None:
    """Print a check that does not apply here, and why."""
    print(f"skip {name}: {why}")


def route(name: str, url: str, want: int) -> bool:
    """Check that a GET of ``url`` answers ``want``."""
    reply = fetch("GET", url)
    return check(name, reply.status == want, reply.why())


def until(probe: Callable[[], Any], timeout: float, every: float = 1) -> Any:
    """Call ``probe`` until it returns something truthy or ``timeout`` seconds pass."""
    deadline = time.monotonic() + timeout
    while True:
        found = probe()
        if found or time.monotonic() >= deadline:
            return found or None
        time.sleep(every)


# --- what the client expects ---------------------------------------------------


@dataclass(frozen=True)
class Expect:
    """One question every channel is asked, and what its answer must be.

    With ``phrases`` (the client's [smoke] table) the question must be
    answered: sent with every phrase in auto mode, held in draft mode. Without
    them any decision passes, as long as the visitor's replies match it.
    """

    question: str
    phrases: tuple[str, ...] = ()
    mode: str = "off"
    label: str = ""
    """What a check's line adds after the channel, such as ", question 2"; empty for one."""
    models: bool = False
    """True in a model change's gate (--models): a model route must have classified it."""

    @property
    def strict(self) -> bool:
        """True when the client named a question and what its answer says."""
        return bool(self.phrases)


def expectations(
    client_toml: str, mode: str, questions: list[dict[str, Any]] | None = None
) -> list[Expect]:
    """What to ask, in order, from the client's configuration and the bundle's delivery mode.

    ``questions`` are the known questions the running service gave
    (:func:`service_questions`): the settings it runs now, which a console
    change may have moved from the file. Without them they come from the
    client's file: the [smoke] table's own question, then each of its
    [[smoke.questions]] (the service validates the table when it starts:
    inbox_core.config). The mode comes from the file's [delivery] when none is given.
    """
    data: dict[str, Any] = {}
    if client_toml:
        with open(client_toml, "rb") as handle:
            data = tomllib.load(handle)
    found = data.get("delivery")
    delivery: dict[str, Any] = found if isinstance(found, dict) else {}
    mode = mode or str(delivery.get("mode") or "off")
    tables: list[Any] = questions if questions is not None else []
    smoke = data.get("smoke")
    if questions is None and isinstance(smoke, dict):
        listed = smoke.get("questions")
        tables = [smoke, *(listed if isinstance(listed, list) else [])]
    asked = [
        Expect(
            str(table["question"]),
            tuple(str(p) for p in table.get("answer_contains") or []),
            mode,
        )
        for table in tables
        if isinstance(table, dict) and table.get("question")
    ]
    if len(asked) > 1:
        asked = [replace(e, label=f", question {n}") for n, e in enumerate(asked, 1)]
    return asked or [Expect(OTHER_QUESTION, (), mode)]


def expectation(client_toml: str, mode: str) -> Expect:
    """The first question to ask (:func:`expectations`)."""
    return expectations(client_toml, mode)[0]


def folded(text: str) -> str:
    """``text`` for comparing: no accents (đ is d), no case, single spaces."""
    decomposed = unicodedata.normalize("NFKD", text.replace("đ", "d").replace("Đ", "D"))
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(plain.casefold().split())


def judge_decision(
    record: dict[str, Any], replies: list[str], expect: Expect, channel: str = "website"
) -> list[bool]:
    """Check one audit record, and the replies the visitor got, against ``expect``."""
    decision = str(record.get("decision", ""))
    sources = [str(source) for source in record.get("sources") or []]
    delivery = str(record.get("delivery", ""))
    print(
        f"     {channel}: decided {decision}, category {record.get('category')}, "
        f"delivery {delivery or 'none'}, sources {len(sources)}"
    )
    results: list[bool] = []
    if expect.models:
        classifier = str(record.get("classifier", ""))
        results.append(
            check(
                f"{channel}: a model route classified the message",
                classifier not in (UNAVAILABLE, *NO_MODEL),
                "no model route answered: the classifier was unavailable"
                if classifier == UNAVAILABLE
                else "no model was asked",
            )
        )
    held = expect.strict and expect.mode == "draft"
    answered = expect.strict and expect.mode == "auto"
    if held:
        results.append(
            check(f"{channel}: the answer is held for a person", decision == "answer_held")
        )
    if answered:
        results.append(
            check(
                f"{channel}: the question is answered",
                decision == "answered" and delivery == "sent",
                f"{decision or 'no decision'}, delivery {delivery or 'none'}",
            )
        )
    results.append(
        check(
            f"{channel}: the visitor got a reply exactly when one was sent"
            " (none while held for a person)",
            bool(replies) == (delivery == "sent"),
        )
    )
    results.append(
        check(
            f"{channel}: no reply names a source to the visitor",
            not any("Source" in reply or any(s in reply for s in sources) for reply in replies),
        )
    )
    if answered:
        text = folded(" ".join(replies))
        missing = [phrase for phrase in expect.phrases if folded(phrase) not in text]
        results.append(
            check(
                f"{channel}: the answer says what the client's [smoke] table expects",
                not missing,
                "missing " + ", ".join(repr(p) for p in missing),
            )
        )
    elif expect.strict:
        skip(f"{channel}: the answer's words", f"the answer is not sent in {expect.mode} mode")
    if held or answered or decision in ("answered", "answer_held"):
        results.append(
            check(f"{channel}: the audit record keeps the answer's sources", bool(sources))
        )
    else:
        skip(
            f"{channel}: the audit record keeps the answer's sources",
            "the question was not answered",
        )
    return results


# --- the bundle's insides --------------------------------------------------------

AUDIT_PATH = "/data/audit/audit.jsonl"
"""Where demo.sh has the service keep its audit records (INBOX_CORE_AUDIT_PATH)."""


def compose_exec(project: str, env_file: str, *command: str) -> subprocess.CompletedProcess[str]:
    """``command`` in the running service's container."""
    return subprocess.run(  # noqa: S603 - fixed arguments
        [  # noqa: S607
            "docker",
            "compose",
            "-p",
            project,
            "-f",
            os.environ.get("SMOKE_COMPOSE_FILE") or str(HERE / "compose.yaml"),
            *(["--env-file", env_file] if env_file else []),
            "exec",
            "-T",
            "inbox-core",
            *command,
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


SERVICE_PYTHON = "/app/.venv/bin/python"
"""The service's own interpreter in its image (deploy/chatwoot/Dockerfile)."""


def service_modes(
    project: str, env_file: str, inboxes: list[tuple[int, str]]
) -> dict[str, Any] | None:
    """The running service's delivery modes: every channel, each kind, each inbox given.

    ``inboxes`` are (id, Chatwoot channel type) pairs. None when the service
    could not say.
    """
    asked = [f"--inbox={number}:{kind}" for number, kind in inboxes]
    try:
        done = compose_exec(
            project, env_file, SERVICE_PYTHON, "-m", "inbox_core.chatwoot", "modes", *asked
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = [line for line in done.stdout.splitlines() if line.startswith("{")]
    if done.returncode != 0 or not lines:
        return None
    report = json.loads(lines[-1])
    return report if isinstance(report, dict) else None


def service_questions(project: str, env_file: str) -> list[dict[str, Any]] | None:
    """The known questions of the settings the running service runs, or None when it cannot say.

    Read through ``python -m inbox_core.chatwoot questions`` in its container,
    so a question changed in the console is the one asked. The command reads
    the newest version that validates without building it, so for a version the
    service skipped for not building, these are that version's questions.
    """
    try:
        done = compose_exec(
            project, env_file, SERVICE_PYTHON, "-m", "inbox_core.chatwoot", "questions"
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = [line for line in done.stdout.splitlines() if line.startswith("[")]
    if done.returncode != 0 or not lines:
        return None
    report = json.loads(lines[-1])
    return report if isinstance(report, list) else None


def plain_check_name() -> str:
    """A check's contact name the service did not make, so a service that makes them caps it."""
    return CHECK_SENDER_PREFIX + secrets.token_hex(8)


def check_name(project: str, env_file: str) -> str:
    """A new name for one check's contact, made by the running service so it skips the caps.

    Read through ``python -m inbox_core.chatwoot check-name`` in its container.
    A service from before that command has none, and takes any name with the
    prefix as a check of its own, so a plain one is used when it cannot make one.
    """
    try:
        done = compose_exec(
            project, env_file, SERVICE_PYTHON, "-m", "inbox_core.chatwoot", "check-name"
        )
    except (OSError, subprocess.TimeoutExpired):
        return plain_check_name()
    lines = [line for line in done.stdout.splitlines() if line.startswith("{")]
    said = json.loads(lines[-1]) if done.returncode == 0 and lines else {}
    name = said.get("name") if isinstance(said, dict) else None
    if isinstance(name, str) and name.startswith(CHECK_SENDER_PREFIX):
        return name
    return plain_check_name()


def audit_records(project: str, env_file: str, conversation_id: int | None) -> list[dict[str, Any]]:
    """The service's audit records for one conversation, from its file on the data volume."""
    if conversation_id is None:
        return []
    lines = compose_exec(
        project, env_file, "sh", "-c", f"if [ -f {AUDIT_PATH} ]; then cat {AUDIT_PATH}; fi"
    ).stdout
    records: list[dict[str, Any]] = []
    for line in lines.splitlines():
        if line.startswith("{"):
            record = json.loads(line)
            if record.get("thread_key") == str(conversation_id):
                records.append(record)
    return records


# --- Chatwoot, as the visitor and as the owner -------------------------------------


class Visitor:
    """A new visitor on the widget, through its own API.

    ``name`` names the visitor's contact; without one, a plain check name the
    service caps like anyone's, as ``deploy/tests/backup_e2e.sh`` builds one.
    """

    def __init__(self, chat: str, website_token: str, name: str = "") -> None:
        self.chat = chat
        self.query = f"?website_token={website_token}"
        self.name = name or plain_check_name()
        self.auth: dict[str, str] = {}
        self.refused = ""
        """Why the question was not taken, once ``ask`` has returned None."""

    def ask(self, question: str) -> int | None:
        """Start a conversation with ``question``, as a check's visitor: its id, or None."""
        config = fetch("POST", f"{self.chat}/api/v1/widget/config{self.query}")
        if config.status != 200:
            self.refused = config.why()
            return None
        self.auth = {"X-Auth-Token": config.body["website_channel_config"]["auth_token"]}
        stamp = time.strftime("%a %b %d %Y")
        created = fetch(
            "POST",
            f"{self.chat}/api/v1/widget/conversations{self.query}",
            {
                "contact": {"name": self.name},
                "message": {"content": question, "timestamp": stamp},
            },
            self.auth,
        )
        if created.status != 200:
            self.refused = created.why()
            return None
        conversation_id = created.body.get("id") if isinstance(created.body, dict) else None
        if conversation_id is None:
            self.refused = "no conversation id in the reply"
        return conversation_id

    def replies(self) -> list[str]:
        """Every reply the visitor has been sent so far."""
        if not self.auth:
            return []
        found = fetch(
            "GET", f"{self.chat}/api/v1/widget/messages{self.query}", headers=self.auth
        ).body
        messages = found if isinstance(found, list) else (found or {}).get("payload", [])
        return [str(m.get("content") or "") for m in messages if m.get("message_type") == OUTGOING]


@dataclass(frozen=True)
class Inbox:
    """One Chatwoot inbox a check goes to: what it is called and how Meta names it."""

    id: int
    name: str
    channel: str
    meta_id: str = ""
    reauthorization_required: bool = False
    phone_number: str = ""
    app_secret: str = field(default="", repr=False)

    @property
    def channel_type(self) -> str:
        """Chatwoot's channel type for the inbox."""
        return META_TYPES.get(self.channel, "")


META_TYPES = {
    "Messenger": "Channel::FacebookPage",
    "Instagram": "Channel::Instagram",
    "WhatsApp": "Channel::Whatsapp",
}
"""Chatwoot's channel type of each Meta channel the checks write to."""
WEBSITE_TYPE = "Channel::WebWidget"


class Owner:
    """The dashboard's administrator, through Chatwoot's API."""

    def __init__(self, chat: str, account_id: int, token: str) -> None:
        self.base = f"{chat}/api/v1/accounts/{account_id}"
        self.headers = {"api_access_token": token}

    def call(self, method: str, path: str, body: Any = None) -> Reply:
        """One request to the account's API, as the administrator."""
        return fetch(method, f"{self.base}{path}", body, self.headers)

    def inboxes(self) -> list[Inbox] | Reply:
        """Every Messenger, Instagram and WhatsApp inbox, or the reply that refused to list them."""
        reply = self.call("GET", "/inboxes")
        if reply.status != 200 or not isinstance(reply.body, dict):
            return reply
        found = []
        for inbox in reply.body.get("payload") or []:
            kind = {chatwoot: name for name, chatwoot in META_TYPES.items()}
            channel = kind.get(str(inbox.get("channel_type")))
            # WhatsApp's own webhook only reaches an inbox on Meta's Cloud API;
            # Chatwoot's other providers (360dialog, Twilio) are not checked here.
            cloud = channel == "WhatsApp" and inbox.get("provider") == "whatsapp_cloud"
            if channel and (channel != "WhatsApp" or cloud):
                config = inbox.get("provider_config")
                meta_id = (
                    inbox.get("page_id")
                    if channel == "Messenger"
                    else (config or {}).get("phone_number_id")
                    if channel == "WhatsApp" and isinstance(config, dict)
                    else inbox.get("instagram_id")
                )
                found.append(
                    Inbox(
                        int(inbox["id"]),
                        str(inbox.get("name") or ""),
                        channel,
                        str(meta_id or ""),
                        bool(inbox.get("reauthorization_required")),
                        str(inbox.get("phone_number") or ""),
                        str((config or {}).get("app_secret") or "")
                        if channel == "WhatsApp" and isinstance(config, dict)
                        else "",
                    )
                )
        return found

    def every_inbox(self) -> list[tuple[int, str, str]] | Reply:
        """Every inbox in the account as (id, name, channel type), or the refusing reply."""
        reply = self.call("GET", "/inboxes")
        if reply.status != 200 or not isinstance(reply.body, dict):
            return reply
        return [
            (int(inbox["id"]), str(inbox.get("name") or ""), str(inbox.get("channel_type") or ""))
            for inbox in reply.body.get("payload") or []
        ]

    def conversation(self, conversation_id: int) -> dict[str, Any] | None:
        """The conversation, as the dashboard reads it; None when there is none."""
        reply = self.call("GET", f"/conversations/{conversation_id}")
        return reply.body if reply.status == 200 and isinstance(reply.body, dict) else None

    def messages(self, conversation_id: int) -> list[dict[str, Any]]:
        """Every message in the conversation, notes included."""
        reply = self.call("GET", f"/conversations/{conversation_id}/messages")
        body = reply.body if reply.status == 200 and isinstance(reply.body, dict) else {}
        return list(body.get("payload") or [])

    def replies(self, conversation_id: int) -> list[str]:
        """The replies the visitor was sent: outgoing, and not a private note."""
        return [
            str(m.get("content") or "")
            for m in self.messages(conversation_id)
            if m.get("message_type") == OUTGOING and not m.get("private")
        ]

    def contact_named(self, name: str) -> int | None:
        """The id of the contact with exactly this name, if there is one."""
        reply = self.call("GET", f"/contacts/search?q={urllib.parse.quote(name)}")
        body = reply.body if reply.status == 200 and isinstance(reply.body, dict) else {}
        for contact in body.get("payload") or []:
            if contact.get("name") == name:
                return int(contact["id"])
        return None

    def conversation_of(self, contact_id: int, inbox_id: int) -> int | None:
        """The contact's conversation in the inbox, if there is one."""
        reply = self.call("GET", f"/contacts/{contact_id}/conversations")
        body = reply.body if reply.status == 200 and isinstance(reply.body, dict) else {}
        for conversation in body.get("payload") or []:
            if conversation.get("inbox_id") == inbox_id:
                return int(conversation["id"])
        return None

    def delete(self, conversation_id: int | None, contact_id: int | None) -> list[str]:
        """Delete a check's conversation and its contact: what could not be deleted."""
        failed = []
        if conversation_id is not None:
            reply = self.call("DELETE", f"/conversations/{conversation_id}")
            if reply.status not in (200, 204, 404):
                failed.append(f"conversation {conversation_id}: {reply.why()}")
        if contact_id is not None:
            reply = self.call("DELETE", f"/contacts/{contact_id}")
            if reply.status not in (200, 204, 404):
                failed.append(f"contact {contact_id}: {reply.why()}")
        return failed


# --- one channel ---------------------------------------------------------------------


@dataclass
class Run:
    """Everything one channel's check needs."""

    args: argparse.Namespace
    expect: Expect
    """The question being asked now."""
    owner: Owner | None
    results: list[bool] = field(default_factory=list)
    modes: dict[int, dict[str, str]] = field(default_factory=dict)
    """The service's mode for each inbox checked, by inbox id; empty when it could not say."""
    questions: tuple[Expect, ...] = ()
    """Every question to ask on each channel, in order; empty for ``expect`` alone."""
    contact_name: Callable[[], str] = plain_check_name
    """A new name for each check's contact; ``main`` has the running service make each."""

    def each_question(self) -> Iterator[Expect]:
        """Make each question in turn the one being asked."""
        for expect in self.questions or (self.expect,):
            self.expect = expect
            yield expect

    def ask_modes(self, inboxes: list[tuple[int, str]]) -> None:
        """Ask the running service the mode of each inbox to check, and check that it says.

        An inbox id of 0 (the website chat's, when --inbox-id is not given)
        takes the mode of the website chat as a kind of channel.
        """
        known = [(number, kind) for number, kind in inboxes if number > 0]
        report = service_modes(self.args.compose_project, self.args.compose_env_file, known)
        self.results.append(
            check(
                "the service says each inbox's delivery mode",
                report is not None,
                f"python -m inbox_core.chatwoot modes failed; expecting {self.expect.mode} mode",
            )
        )
        if report is None:
            return
        website = (report.get("channels") or {}).get("web_widget")
        if website is not None:
            self.modes[0] = {key: str(website.get(key, "")) for key in ("mode", "from", "said")}
        for inbox in report.get("inboxes") or []:
            self.modes[int(inbox["id"])] = {
                "mode": str(inbox["mode"]),
                "from": str(inbox["from"]),
                "said": str(inbox.get("said", "")),
            }

    def expect_in(self, inbox_id: int) -> Expect:
        """What the inbox's answer must be: in its own mode, when the service said it."""
        mode = self.modes.get(inbox_id, {}).get("mode")
        return replace(self.expect, mode=mode) if mode else self.expect

    def record_of(self, conversation_id: int) -> dict[str, Any] | None:
        """The service's last audit record for the conversation, once it has written one.

        The service writes it after delivering the reply, if any.
        """
        records = until(
            lambda: audit_records(
                self.args.compose_project, self.args.compose_env_file, conversation_id
            ),
            self.args.timeout,
            every=2,
        )
        return records[-1] if records else None

    def decided(
        self,
        channel: str,
        conversation_id: int,
        replies: Callable[[], list[str]],
        inbox_id: int = 0,
    ) -> dict[str, Any] | None:
        """Wait for the service's decision and judge it with the visitor's replies."""
        expect = self.expect_in(inbox_id)
        mode = self.modes.get(inbox_id)
        if mode is not None:
            print(f"     {channel}: in {mode['mode']} mode, {mode['said'] or mode['from']}")
        record = self.record_of(conversation_id)
        self.results.append(
            check(
                f"{channel}: the service decided what to do with it",
                record is not None,
                f"no audit record within {self.args.timeout:g} s",
            )
        )
        if record is not None:
            got = replies()
            if not got and record.get("delivery") == "sent":
                # The reply was posted before the record was written: read it again.
                got = until(replies, 5) or []
            if mode is not None:
                self.results.append(
                    check(
                        f"{channel}: handled in the inbox's own mode",
                        (record.get("mode"), record.get("mode_from"))
                        == (mode["mode"], mode["from"]),
                        f"recorded {record.get('mode')} ({record.get('mode_from') or 'no source'})"
                        f", not {mode['mode']} ({mode['from']})",
                    )
                )
            self.results.extend(judge_decision(record, got, expect, channel))
        return record

    def landed(
        self, channel: str, conversation_id: int, inbox: Inbox | int, record: dict[str, Any] | None
    ) -> int | None:
        """Check the conversation is in Chatwoot, in the right inbox: its contact's id."""
        if self.owner is None:
            return None
        inbox_id = inbox.id if isinstance(inbox, Inbox) else inbox
        found = self.owner.conversation(conversation_id)
        messages = self.owner.messages(conversation_id) if found else []
        asked = any(
            m.get("message_type") == 0 and m.get("content") == self.expect.question
            for m in messages
        )
        sent = record is not None and record.get("delivery") == "sent"
        answered = any(m.get("message_type") == OUTGOING and not m.get("private") for m in messages)
        why = (
            "not in Chatwoot"
            if found is None
            else f"in inbox {found.get('inbox_id')}, not {inbox_id}"
            if found.get("inbox_id") != inbox_id
            else "the question is not in it"
            if not asked
            else "the reply is not in it"
        )
        self.results.append(
            check(
                f"{channel}: the conversation is in Chatwoot's inbox with the question"
                + (" and the reply" if sent else ""),
                found is not None
                and found.get("inbox_id") == inbox_id
                and asked
                and (answered or not sent),
                why,
            )
        )
        sender = ((found or {}).get("meta") or {}).get("sender") or {}
        return int(sender["id"]) if sender.get("id") is not None else None

    def cleaned(self, channel: str, conversation_id: int | None, contact_id: int | None) -> None:
        """Delete the check's conversation and contact, and check that it worked."""
        if self.owner is None or (conversation_id is None and contact_id is None):
            return
        failed = self.owner.delete(conversation_id, contact_id)
        self.results.append(
            check(
                f"{channel}: the check's conversation and contact are deleted",
                not failed,
                "; ".join(failed),
            )
        )


def website(run: Run) -> None:
    """Ask each question on the website chat, each as a new visitor through the widget's API."""
    for expect in run.each_question():
        website_once(run, "website" + expect.label)


def website_once(run: Run, channel: str) -> None:
    """Ask the question being asked, as one new visitor."""
    visitor = Visitor(run.args.chat, run.args.website_token, run.contact_name())
    conversation_id = visitor.ask(run.expect.question)
    run.results.append(
        check(
            f"{channel}: a visitor's question is taken",
            conversation_id is not None,
            visitor.refused,
        )
    )
    if conversation_id is None:
        run.results.append(
            check(
                f"{channel}: the service decided what to do with it", False, "no question was taken"
            )
        )
        return
    contact_id = None
    try:
        record = run.decided(channel, conversation_id, visitor.replies, run.args.inbox_id)
        if run.owner is not None:
            contact_id = run.landed(channel, conversation_id, run.args.inbox_id, record)
    finally:
        run.cleaned(channel, conversation_id, contact_id)


def meta_secret(channel: str) -> tuple[str, str]:
    """The app secret to sign ``channel``'s webhook with, and the setting it came from.

    The one deploy/chatwoot/seed_installation.rb gives Chatwoot: for Instagram, Unified
    Login's when INSTAGRAM_CONFIGURATION_ID is set, else Instagram Login's. A WhatsApp
    inbox keeps its own app secret in Chatwoot and the administrator's inbox listing
    returns it, so it has no setting (see ``Inbox.app_secret``).
    """
    if channel == "Messenger":
        names: tuple[str, ...] = ("FB_APP_SECRET",)
    elif os.environ.get("INSTAGRAM_CONFIGURATION_ID"):
        names = ("INSTAGRAM_UNIFIED_APP_SECRET", "FB_APP_SECRET")
    else:
        names = ("INSTAGRAM_APP_SECRET",)
    for name in names:
        if os.environ.get(name):
            return os.environ[name], name
    return "", " or ".join(names)


def whatsapp_webhook(inbox: Inbox, sender: str, name: str, question: str) -> tuple[str, bytes]:
    """The path and body Meta's WhatsApp Cloud API posts for one text message.

    ``sender`` is the customer's phone number as digits and ``name`` their profile name.
    """
    business = "".join(ch for ch in inbox.phone_number if ch.isdigit())
    value = {
        "messaging_product": "whatsapp",
        "metadata": {"display_phone_number": business, "phone_number_id": inbox.meta_id},
        "contacts": [{"profile": {"name": name}, "wa_id": sender}],
        "messages": [
            {
                "from": sender,
                "id": f"wamid.{name}",
                "timestamp": str(int(time.time())),
                "type": "text",
                "text": {"body": question},
            }
        ],
    }
    body = {
        "object": "whatsapp_business_account",
        "entry": [{"id": inbox.meta_id, "changes": [{"field": "messages", "value": value}]}],
    }
    path = f"/webhooks/whatsapp/{urllib.parse.quote(inbox.phone_number, safe='')}"
    return path, json.dumps(body, separators=(",", ":")).encode()


def meta_webhook(inbox: Inbox, sender: str, question: str) -> tuple[str, bytes]:
    """The path and body Meta posts for one text message from ``sender`` to ``inbox``."""
    now = int(time.time() * 1000)
    message = {
        "sender": {"id": sender},
        "recipient": {"id": inbox.meta_id},
        "timestamp": now,
        "message": {"mid": f"m_{sender}", "text": question},
    }
    kind, path = (
        ("page", "/bot") if inbox.channel == "Messenger" else ("instagram", "/webhooks/instagram")
    )
    body = {"object": kind, "entry": [{"id": inbox.meta_id, "time": now, "messaging": [message]}]}
    return path, json.dumps(body, separators=(",", ":")).encode()


def signed(secret: str, body: bytes) -> dict[str, str]:
    """Meta's signature headers on ``body``: Messenger checks the first, Instagram the second."""
    sha1 = hmac.new(secret.encode(), body, hashlib.sha1).hexdigest()
    sha256 = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return {"X-Hub-Signature": f"sha1={sha1}", "X-Hub-Signature-256": f"sha256={sha256}"}


def meta(run: Run, inbox: Inbox) -> None:
    """Send ``inbox`` each question the way Meta does, each from a new sender no one can be."""
    owner = run.owner
    if owner is None:
        return
    channel = f"{inbox.channel} ({inbox.name or inbox.id})"
    strict = run.args.strict
    if inbox.reauthorization_required:
        run.results.append(
            warn(
                f"{channel}: the inbox is connected",
                "Chatwoot needs it reconnected to Meta (Settings, Inboxes)",
                strict,
            )
        )
        return
    if inbox.channel == "WhatsApp":
        secret, setting = inbox.app_secret, "app secret in the inbox's settings in Chatwoot"
    else:
        secret, setting = meta_secret(inbox.channel)
    if not secret:
        run.results.append(
            warn(
                f"{channel}: a message can be sent the way Meta does",
                f"no {setting}" if inbox.channel == "WhatsApp" else f"no {setting} in the settings",
                strict,
            )
        )
        return
    if not inbox.meta_id or (inbox.channel == "WhatsApp" and not inbox.phone_number):
        run.results.append(
            check(
                f"{channel}: a message can be sent the way Meta does",
                False,
                "Chatwoot gives no Meta id",
            )
        )
        return
    for expect in run.each_question():
        meta_once(run, owner, inbox, channel + expect.label, secret)


def meta_once(run: Run, owner: Owner, inbox: Inbox, channel: str, secret: str) -> None:
    """Send ``inbox`` the question being asked, from one new sender."""
    sender = run.contact_name()
    if inbox.channel == "WhatsApp":
        path, body = whatsapp_webhook(
            inbox, FICTIONAL_NUMBER + f"{secrets.randbelow(100):02d}", sender, run.expect.question
        )
    else:
        path, body = meta_webhook(inbox, sender, run.expect.question)
    accepted = fetch("POST", f"{run.args.chat}{path}", headers=signed(secret, body), raw=body)
    run.results.append(
        check(
            f"{channel}: Chatwoot takes the signed webhook", accepted.status == 200, accepted.why()
        )
    )
    if accepted.status != 200:
        return
    contact_id = until(lambda: owner.contact_named(sender), run.args.timeout)
    conversation_id = (
        until(lambda: owner.conversation_of(contact_id, inbox.id), run.args.timeout)
        if contact_id is not None
        else None
    )
    try:
        run.results.append(
            check(
                f"{channel}: the message starts a conversation",
                conversation_id is not None,
                f"none in Chatwoot within {run.args.timeout:g} s",
            )
        )
        if conversation_id is None:
            return
        started: int = conversation_id
        record = run.decided(channel, started, lambda: owner.replies(started), inbox.id)
        run.landed(channel, started, inbox, record)
    finally:
        if contact_id is None:
            # Chatwoot may have been slower than the wait: one last look, so a
            # late conversation is not left in the dashboard either.
            contact_id = owner.contact_named(sender)
            if contact_id is not None:
                conversation_id = owner.conversation_of(contact_id, inbox.id)
        run.cleaned(channel, conversation_id, contact_id)


def main() -> int:
    """Run every check; exit 1 if any failed (a warning passes)."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--page", default="")
    parser.add_argument("--chat", required=True)
    parser.add_argument("--bot", required=True)
    parser.add_argument("--website-token", required=True)
    parser.add_argument("--compose-project", required=True)
    parser.add_argument("--compose-env-file", required=True)
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument(
        "--no-page",
        action="store_true",
        help="skip the demo's own visitor page (a hosted client has none)",
    )
    parser.add_argument(
        "--client-toml", default="", help="the client's configuration, for its [smoke] table"
    )
    parser.add_argument("--account-id", type=int, default=0, help="the client's Chatwoot account")
    parser.add_argument("--inbox-id", type=int, default=0, help="the website chat's inbox")
    parser.add_argument(
        "--mode",
        choices=("", "off", "draft", "auto"),
        default="",
        help="the bundle's delivery mode (DEMO_MODE); empty for the client's own",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="fail, rather than warn, on an inbox to reconnect or with no app secret",
    )
    parser.add_argument(
        "--models",
        action="store_true",
        help="the gate of a model change: also fail a message no model route classified",
    )
    parser.add_argument(
        "--show-modes",
        action="store_true",
        help="print each channel's and inbox's delivery mode, and check nothing",
    )
    args = parser.parse_args()
    if args.show_modes:
        return show_modes(args)

    results: list[bool] = []
    if not args.no_page:
        page = fetch("GET", args.page)
        results.append(
            check(
                "the visitor's page loads",
                page.status == 200 and isinstance(page.body, str) and "This is a demo" in page.body,
                page.why() if page.status != 200 else "HTTP 200, but not the demo's page",
            )
        )
    results.append(route("Chatwoot answers", f"{args.chat}/api", 200))
    results.append(route("the draft tab is served", f"{args.bot}/tab", 200))
    for path in ("/healthz", "/metrics", "/chatwoot/webhook/anything"):
        results.append(route(f"inbox-core {path} is not public", f"{args.bot}{path}", 404))
    results.append(route("Chatwoot's super admin is not public", f"{args.chat}/super_admin", 404))

    owner = owner_of(args)
    live_questions = service_questions(args.compose_project, args.compose_env_file)
    results.append(
        check(
            "the service says its known questions",
            live_questions is not None,
            "python -m inbox_core.chatwoot questions failed; asking the client's file instead",
        )
    )
    questions = [
        replace(expect, models=args.models)
        for expect in expectations(args.client_toml, args.mode, live_questions)
    ]
    run = Run(
        args,
        questions[0],
        owner,
        questions=tuple(questions),
        contact_name=lambda: check_name(args.compose_project, args.compose_env_file),
    )
    inboxes = owner.inboxes() if owner is not None else []
    run.ask_modes(
        [(args.inbox_id, WEBSITE_TYPE)]
        + [(inbox.id, inbox.channel_type) for inbox in inboxes if isinstance(inbox, Inbox)]
        if isinstance(inboxes, list)
        else [(args.inbox_id, WEBSITE_TYPE)]
    )
    if len(questions) > 1:
        print(f"     asking the client's {len(questions)} questions on each channel")
    else:
        print(f"     asking {'the client' if run.expect.strict else 'a general'} question")
    website(run)
    if owner is None:
        skip(
            "Messenger, Instagram and WhatsApp",
            "no CHATWOOT_ADMIN_TOKEN and --account-id to find them",
        )
    else:
        if isinstance(inboxes, Reply):
            run.results.append(
                check(
                    "Chatwoot lists the Messenger, Instagram and WhatsApp inboxes",
                    False,
                    inboxes.why(),
                )
            )
        elif not inboxes:
            skip("Messenger, Instagram and WhatsApp", "no inbox is connected")
        for inbox in inboxes if isinstance(inboxes, list) else []:
            meta(run, inbox)
    results.extend(run.results)
    return 0 if all(results) else 1


def owner_of(args: argparse.Namespace) -> Owner | None:
    """The dashboard's administrator, with CHATWOOT_ADMIN_TOKEN and --account-id."""
    token = os.environ.get("CHATWOOT_ADMIN_TOKEN", "")
    return Owner(args.chat, args.account_id, token) if token and args.account_id else None


def show_modes(args: argparse.Namespace) -> int:
    """Print the mode of every channel, each kind and every inbox, as name=value lines."""
    owner = owner_of(args)
    listed = owner.every_inbox() if owner is not None else []
    if isinstance(listed, Reply):
        print(f"modes_inboxes=unknown ({listed.why()})")
        listed = []
    if owner is None:
        print("modes_inboxes=unknown (no CHATWOOT_ADMIN_TOKEN and --account-id to list them)")
    report = service_modes(
        args.compose_project, args.compose_env_file, [(n, kind) for n, _, kind in listed]
    )
    if report is None:
        print("modes=unknown (the service could not say: is it running?)")
        return 1

    def said(mode: dict[str, Any]) -> str:
        return f"{mode['mode']} ({mode.get('said') or mode['from']})"

    print(f"modes_every_channel={said(report['every_channel'])}")
    for kind, mode in sorted(report["channels"].items()):
        print(f"modes_channel_{kind}={said(mode)}")
    names = {number: name for number, name, _ in listed}
    for inbox in report["inboxes"]:
        kind = inbox["channel"] or inbox["channel_type"] or "unknown channel"
        name = " ".join(names.get(inbox["id"], "").split())
        print(f"modes_inbox_{inbox['id']}={said(inbox)}; {name or 'no name'}, {kind}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
