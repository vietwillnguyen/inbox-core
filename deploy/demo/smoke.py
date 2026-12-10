"""Smoke test for a running demo bundle: every public route, and one answered question.

    ./deploy/demo/demo.sh smoke

Standard library only, so it runs on the server without installing anything.
It asks one question as a new visitor through the widget's own API and waits
for the grounded answer, checks that the answer names no knowledge source to
the visitor and that the service's audit record (read from its file on the
service's data volume, /data/audit/audit.jsonl) keeps the sources, then checks
that what must not be public is not.
Exit code 0 means every check passed. It prints no message text but its own.

With --other-client (demo.sh passes it when the bundle runs another client's
configuration, DEMO_CLIENT_DIR) the shop's own question and source ids mean
nothing, so it asks a general question instead. With it, or with --mode draft
or off (the bundle's DEMO_MODE, which holds answers for a person), it checks
that the visitor got a reply exactly when the service's audit record says one
was sent (an answer or the holding message, which draft mode sends too); an
answer held for a person reaches nobody yet. For the shop in draft mode the
question must be answered and held, with the shop's sources: a hand-off fails.
"""

from __future__ import annotations

import argparse
import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
QUESTION = "What are your opening hours?"
OTHER_QUESTION = "What does your organisation do?"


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


def fetch(method: str, url: str, body: Any = None, headers: dict[str, str] | None = None) -> Any:
    """The status and the parsed JSON (or text) of one request."""
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)  # noqa: S310 - our own URLs
    request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
            raw = response.read().decode()
            status = response.status
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(errors="replace")
    try:
        return status, json.loads(raw)
    except json.JSONDecodeError:
        return status, raw


def check(name: str, ok: bool) -> bool:
    """Print one result line."""
    print(f"{'ok  ' if ok else 'FAIL'} {name}")
    return ok


class Visitor:
    """A new visitor on the widget, through its own API."""

    def __init__(self, chat: str, website_token: str) -> None:
        self.chat = chat
        self.query = f"?website_token={website_token}"
        self.auth: dict[str, str] = {}

    def ask(self, question: str) -> int | None:
        """Start a conversation with ``question``: its id, or None if refused."""
        status, config = fetch("POST", f"{self.chat}/api/v1/widget/config{self.query}")
        if status != 200:
            return None
        self.auth = {"X-Auth-Token": config["website_channel_config"]["auth_token"]}
        stamp = time.strftime("%a %b %d %Y")
        status, created = fetch(
            "POST",
            f"{self.chat}/api/v1/widget/conversations{self.query}",
            {
                "contact": {"name": "Smoke test"},
                "message": {"content": question, "timestamp": stamp},
            },
            self.auth,
        )
        if status != 200:
            return None
        return created.get("id") if isinstance(created, dict) else None

    def replies(self) -> list[str]:
        """Every reply the visitor has been sent so far."""
        if not self.auth:
            return []
        _, found = fetch(
            "GET", f"{self.chat}/api/v1/widget/messages{self.query}", headers=self.auth
        )
        messages = found if isinstance(found, list) else (found or {}).get("payload", [])
        return [str(m.get("content") or "") for m in messages if m.get("message_type") == 1]


def ask(chat: str, website_token: str, timeout: float) -> tuple[int | None, str]:
    """Ask the question as a new visitor: the conversation id and first reply, or ''."""
    visitor = Visitor(chat, website_token)
    conversation_id = visitor.ask(QUESTION)
    if conversation_id is None:
        return None, ""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        replies = visitor.replies()
        if replies:
            return conversation_id, replies[0]
        time.sleep(1)
    return conversation_id, ""


AUDIT_PATH = "/data/audit/audit.jsonl"
"""Where demo.sh has the service keep its audit records (INBOX_CORE_AUDIT_PATH)."""


def audit_records(project: str, env_file: str, conversation_id: int | None) -> list[dict[str, Any]]:
    """The service's audit records for one conversation, from its file on the data volume."""
    if conversation_id is None:
        return []
    lines = subprocess.run(  # noqa: S603 - fixed arguments
        [  # noqa: S607
            "docker",
            "compose",
            "-p",
            project,
            "-f",
            str(HERE / "compose.yaml"),
            "--env-file",
            env_file,
            "exec",
            "-T",
            "inbox-core",
            "sh",
            "-c",
            f"if [ -f {AUDIT_PATH} ]; then cat {AUDIT_PATH}; fi",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    ).stdout
    records: list[dict[str, Any]] = []
    for line in lines.splitlines():
        if line.startswith("{"):
            record = json.loads(line)
            if record.get("thread_key") == str(conversation_id):
                records.append(record)
    return records


def audit_sources(project: str, env_file: str, conversation_id: int | None) -> list[str]:
    """The sources in the service's audit records for one conversation."""
    records = audit_records(project, env_file, conversation_id)
    return [source for record in records for source in record.get("sources") or []]


def decision_checks(
    args: argparse.Namespace, question: str, source_prefix: str, *, held: bool = False
) -> list[bool]:
    """Ask ``question`` and check the visitor got what the service decided."""
    visitor = Visitor(args.chat, args.website_token)
    conversation_id = visitor.ask(question)
    results = [check("a visitor's question is taken", conversation_id is not None)]
    # The audit record is written once the reply, if any, has been delivered.
    deadline = time.monotonic() + args.timeout
    records: list[dict[str, Any]] = []
    while conversation_id is not None and time.monotonic() < deadline:
        records = audit_records(args.compose_project, args.compose_env_file, conversation_id)
        if records:
            break
        time.sleep(2)
    results.append(check("the service decided what to do with it", bool(records)))
    if not records:
        return results
    return results + judge_decision(records[-1], visitor.replies(), source_prefix, held=held)


def judge_decision(
    record: dict[str, Any], replies: list[str], source_prefix: str, *, held: bool = False
) -> list[bool]:
    """Check one audit record against the replies the visitor got.

    An answer, sent or held, must keep sources starting with ``source_prefix``.
    With ``held``, the question must have been answered and held for a person.
    """
    decision = str(record.get("decision", ""))
    sources = [str(source) for source in record.get("sources") or []]
    delivery = str(record.get("delivery", ""))
    print(
        f"     decided: {decision}, category {record.get('category')}, "
        f"delivery {delivery or 'none'}, sources {len(sources)}"
    )
    results: list[bool] = []
    if held:
        results.append(check("the answer is held for a person", decision == "answer_held"))
    results.append(
        check(
            "the visitor got a reply exactly when one was sent (none while held for a person)",
            bool(replies) == (delivery == "sent"),
        )
    )
    results.append(
        check(
            "no reply names a source to the visitor",
            not any("Source" in reply or any(s in reply for s in sources) for reply in replies),
        )
    )
    if held or decision in ("answered", "answer_held"):
        results.append(
            check(
                "the audit record keeps the answer's sources",
                any(source.startswith(source_prefix) for source in sources),
            )
        )
    else:
        print("skip the audit record keeps the answer's sources: the question was not answered")
    return results


def main() -> int:
    """Run every check; exit 1 if any failed."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--page", required=True)
    parser.add_argument("--chat", required=True)
    parser.add_argument("--bot", required=True)
    parser.add_argument("--website-token", required=True)
    parser.add_argument("--compose-project", required=True)
    parser.add_argument("--compose-env-file", required=True)
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument(
        "--other-client",
        action="store_true",
        help="the bundle runs another client's configuration, not the bundled shop's",
    )
    parser.add_argument(
        "--mode",
        choices=("", "off", "draft", "auto"),
        default="",
        help="the bundle's delivery mode (DEMO_MODE); empty for the client's own",
    )
    args = parser.parse_args()

    results: list[bool] = []
    status, page = fetch("GET", args.page)
    results.append(check("the visitor's page loads", status == 200 and "This is a demo" in page))
    results.append(check("Chatwoot answers", fetch("GET", f"{args.chat}/api")[0] == 200))
    results.append(check("the draft tab is served", fetch("GET", f"{args.bot}/tab")[0] == 200))
    for path in ("/healthz", "/metrics", "/chatwoot/webhook/anything"):
        results.append(
            check(f"inbox-core {path} is not public", fetch("GET", f"{args.bot}{path}")[0] == 404)
        )
    admin = fetch("GET", f"{args.chat}/super_admin")[0]
    results.append(check("Chatwoot's super admin is not public", admin == 404))
    if args.other_client:
        results.extend(decision_checks(args, OTHER_QUESTION, ""))
        return 0 if all(results) else 1
    if args.mode in ("off", "draft"):
        results.extend(decision_checks(args, QUESTION, "QCW-", held=args.mode == "draft"))
        return 0 if all(results) else 1
    conversation_id, reply = ask(args.chat, args.website_token, args.timeout)
    results.append(check("a visitor's question gets an answer", bool(reply)))
    results.append(
        check(
            "the answer names no source to the visitor",
            bool(reply) and "Source" not in reply and "QCW-" not in reply,
        )
    )
    # The pipeline writes its audit record after it has delivered the reply, so
    # the reply can arrive first: wait for the record rather than race it.
    deadline = time.monotonic() + 30
    while True:
        sources = audit_sources(args.compose_project, args.compose_env_file, conversation_id)
        found = any(source.startswith("QCW-") for source in sources)
        if found or conversation_id is None or time.monotonic() >= deadline:
            break
        time.sleep(1)
    results.append(
        check(
            "the audit record keeps the answer's sources",
            any(source.startswith("QCW-") for source in sources),
        )
    )
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
