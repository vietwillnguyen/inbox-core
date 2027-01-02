"""``python -m inbox_core.chatwoot`` with ``serve``, ``retention``, ``remind``, ``modes`` and more.

``serve`` runs the service with uvicorn. Its access log is off: a webhook's
URL carries the unguessable path token, which must not reach a log.

``retention --days N [--audit-days M]`` deletes Chatwoot conversations
inactive for N days and their orphaned contacts (with ``CHATWOOT_ADMIN_TOKEN``,
an administrator's token), then erases the core store's content older than N
days, then removes the audit file's records (``INBOX_CORE_AUDIT_PATH``) older
than M days, 400 unless given (:func:`inbox_core.retention.trim_audit`). It
prints a JSON report of counts. ``trim-audit --days M`` does only the last
step, for a client that keeps its conversations until they are deleted on
request.

``erase --contact ID [--contact ID ...]`` erases people on request: each
contact's conversations and the contact in Chatwoot, and the content the core's
store holds from it (:func:`inbox_core.chatwoot.erase.erase_contact`), with
``CHATWOOT_ADMIN_TOKEN``. It prints a JSON report of ids and counts, and exits
1 when something could not be deleted (run it again) and 3 when a contact was
found nowhere (nothing left to erase, or a wrong id).

``remind`` sends the client's reminders (``[notifications]`` with the
``reminder`` event) for hand-offs and held drafts still waiting, once, with a
link to the conversation in Chatwoot, and prints a JSON report of counts. Run
it every few minutes from cron or a scheduler.

``report --since T --until T`` prints, as JSON numbers only, what the client's
audit file and store show for the window (:mod:`inbox_core.chatwoot.report`).

``modes`` prints, as JSON, the delivery mode each message would be delivered
under, and where it was set (:class:`inbox_core.delivery.DeliveryModes`):
for every channel, for each channel kind, and for each ``--inbox ID:TYPE``
given (a Chatwoot inbox id and its channel type, such as
``3:Channel::WebWidget``). It reads only the client's configuration and the
``INBOX_CORE_MODE`` settings, exactly as the service does, so the demo's smoke
test and its status ask the running service's own container.

``check-name`` prints, as JSON, a new contact name for one of the deployment's
own channel checks, made with ``INBOX_CORE_TAB_SECRET``
(:mod:`inbox_core.chatwoot.check_names`): the service skips the send caps for
a check only when it made its contact's name, so the smoke test asks the
running service's own container for each.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from inbox_core.chatwoot.settings import ChatwootSettings

__all__ = ["main"]


def main(argv: Sequence[str] | None = None) -> int:
    """Parse the command line and run it."""
    parser = argparse.ArgumentParser(prog="python -m inbox_core.chatwoot")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="run the webhook and draft tab service")
    serve.add_argument("--host", default="0.0.0.0")  # noqa: S104 - inside a container
    serve.add_argument("--port", type=int, default=8000)
    retention = commands.add_parser("retention", help="delete old transcripts and content")
    retention.add_argument("--days", type=int, required=True)
    retention.add_argument("--audit-days", type=int, help="keep audit records this long (400)")
    trim = commands.add_parser("trim-audit", help="remove audit records older than N days")
    trim.add_argument("--days", type=int, required=True)
    erase = commands.add_parser("erase", help="erase a person on request, by contact id")
    erase.add_argument(
        "--contact", type=int, action="append", required=True, help="a Chatwoot contact id"
    )
    commands.add_parser("remind", help="remind about hand-offs and drafts still waiting")
    commands.add_parser("suggest", help="write the suggested answers that are due")
    report = commands.add_parser("report", help="message counts for a window, numbers only")
    report.add_argument("--since", required=True, help="ISO 8601 start, inclusive (UTC)")
    report.add_argument("--until", required=True, help="ISO 8601 end, exclusive (UTC)")
    modes = commands.add_parser("modes", help="the delivery mode of each channel and inbox")
    modes.add_argument(
        "--inbox",
        action="append",
        default=[],
        metavar="ID:TYPE",
        help="an inbox id and its Chatwoot channel type, such as 3:Channel::WebWidget",
    )
    commands.add_parser("questions", help="the known questions of the settings it runs, as JSON")
    commands.add_parser("check-name", help="a new contact name for a channel check, as JSON")
    args = parser.parse_args(argv)
    from inbox_core.observability import configure_logging

    configure_logging(
        service="chatwoot", client=os.environ.get("INBOX_CORE_CLIENT", ""), env=os.environ
    )
    if args.command == "modes":
        return _modes(args.inbox, parser)
    if args.command == "report":
        return _report(args.since, args.until, parser)
    if args.command == "questions":
        return _questions(parser)
    if args.command == "check-name":
        return _check_name(parser)
    if args.command == "trim-audit":
        days = _audit_days_or_exit(args.days, parser)
        print(json.dumps({"audit": _trim_audit(days)}, sort_keys=True))
        return 0

    from inbox_core.chatwoot.settings import ChatwootSettings

    settings = ChatwootSettings.from_env()
    if args.command == "retention":
        if args.days < 1:
            parser.error("--days must be at least 1")
        audit_days = _audit_days_or_exit(args.audit_days, parser)
        from sqlalchemy import create_engine

        from inbox_core.chatwoot.api import ChatwootApi
        from inbox_core.chatwoot.retention import run_chatwoot_retention
        from inbox_core.retention import run_retention
        from inbox_core.store.sqlalchemy import SqlAlchemyConversationStore, create_schema

        admin_token = os.environ.get("CHATWOOT_ADMIN_TOKEN", "").strip()
        if not admin_token:
            parser.error("CHATWOOT_ADMIN_TOKEN is not set")
        admin = ChatwootApi(settings.chatwoot_url, settings.account_id, admin_token)
        chatwoot = run_chatwoot_retention(admin, days=args.days)
        engine = create_engine(settings.database_url)
        create_schema(engine)
        core = run_retention(SqlAlchemyConversationStore(engine), days=args.days)
        engine.dispose()
        done = {
            "chatwoot": chatwoot.to_dict(),
            "core": core.to_dict(),
            "audit": _trim_audit(audit_days),
        }
        print(json.dumps(done, sort_keys=True))
        return 0

    if args.command == "erase":
        return _erase(settings, args.contact, parser)

    if args.command == "remind":
        return _remind(settings, parser)
    if args.command == "suggest":
        return _suggest(settings, parser)

    import uvicorn

    from inbox_core.chatwoot.app import build_service
    from inbox_core.chatwoot.service import create_app

    parts = build_service(settings)
    try:
        uvicorn.run(create_app(parts.service), host=args.host, port=args.port, access_log=False)
    finally:
        parts.store.close()
    return 0


def _erase(
    settings: ChatwootSettings, contacts: Sequence[int], parser: argparse.ArgumentParser
) -> int:
    from sqlalchemy import create_engine

    from inbox_core.chatwoot.api import ChatwootApi
    from inbox_core.chatwoot.erase import erase_contact
    from inbox_core.store.sqlalchemy import SqlAlchemyConversationStore, create_schema

    if any(contact < 1 for contact in contacts):
        parser.error("--contact must be a Chatwoot contact id, at least 1")
    admin_token = os.environ.get("CHATWOOT_ADMIN_TOKEN", "").strip()
    if not admin_token:
        parser.error("CHATWOOT_ADMIN_TOKEN is not set")
    admin = ChatwootApi(settings.chatwoot_url, settings.account_id, admin_token)
    engine = create_engine(settings.database_url)
    create_schema(engine)
    store = SqlAlchemyConversationStore(engine)
    try:
        reports = [erase_contact(admin, store, contact_id=c) for c in dict.fromkeys(contacts)]
    finally:
        engine.dispose()
    print(
        json.dumps(
            {"account": settings.account_id, "contacts": [r.to_dict() for r in reports]},
            sort_keys=True,
        )
    )
    if any(r.failures for r in reports):
        print("some of it could not be deleted: run the same command again", file=sys.stderr)
        return 1
    nowhere = [r.contact for r in reports if not r.found_in_chatwoot and not r.messages_erased]
    if nowhere:
        listed = ", ".join(str(c) for c in nowhere)
        print(
            f"contact {listed}: nothing found in Chatwoot or in the store; already erased,"
            f" or not a contact of account {settings.account_id}",
            file=sys.stderr,
        )
        return 3
    return 0


def _audit_days_or_exit(days: int | None, parser: argparse.ArgumentParser) -> int:
    from inbox_core.retention import AUDIT_DAYS, MIN_AUDIT_DAYS

    if days is None:
        return AUDIT_DAYS
    if days < MIN_AUDIT_DAYS:
        parser.error(f"the audit period must be at least {MIN_AUDIT_DAYS} days")
    return days


def _trim_audit(days: int) -> dict[str, object] | None:
    """Trim the service's audit file, or None when the service keeps no audit file."""
    from inbox_core.retention import trim_audit

    audit = os.environ.get("INBOX_CORE_AUDIT_PATH", "").strip()
    return trim_audit(audit, days=days).to_dict() if audit else None


def _modes(inboxes: Sequence[str], parser: argparse.ArgumentParser) -> int:
    from pathlib import Path

    from inbox_core.chatwoot.app import delivery_modes, running_config
    from inbox_core.chatwoot.service import channel_kind
    from inbox_core.chatwoot.settings import SettingsError
    from inbox_core.config import ConfigError
    from inbox_core.delivery import CHANNEL_KINDS, ModeChoice
    from inbox_core.examples.demo import EXAMPLE_DIR

    asked: list[tuple[int, str]] = []
    for entry in inboxes:
        number, _, channel_type = entry.partition(":")
        if not number.isdigit() or int(number) < 1:
            parser.error(f"--inbox {entry!r}: give an inbox id and its type, ID:TYPE")
        asked.append((int(number), channel_type))
    config_path = os.environ.get("INBOX_CORE_CONFIG", "").strip()
    try:
        resolved = delivery_modes(
            running_config(
                Path(config_path or EXAMPLE_DIR / "client.toml"),
                os.environ.get("INBOX_CORE_DATABASE_URL", "").strip(),
            ),
            os.environ,
        )
    except (ConfigError, SettingsError) as exc:
        parser.error(str(exc))

    def shown(choice: ModeChoice) -> dict[str, str]:
        return {"mode": choice.mode.value, "from": choice.source, "said": choice.origin()}

    report = {
        "every_channel": shown(resolved.resolve()),
        "channels": {kind: shown(resolved.resolve(kind)) for kind in CHANNEL_KINDS},
        "inboxes": [
            {
                "id": number,
                "channel_type": channel_type,
                "channel": channel_kind(channel_type),
                **shown(resolved.resolve(channel_kind(channel_type), str(number))),
            }
            for number, channel_type in asked
        ],
    }
    print(json.dumps(report, sort_keys=True))
    return 0


def _questions(parser: argparse.ArgumentParser) -> int:
    from pathlib import Path

    from inbox_core.chatwoot.app import running_config
    from inbox_core.chatwoot.settings import SettingsError
    from inbox_core.config import ConfigError
    from inbox_core.examples.demo import EXAMPLE_DIR

    config_path = os.environ.get("INBOX_CORE_CONFIG", "").strip()
    try:
        config = running_config(
            Path(config_path or EXAMPLE_DIR / "client.toml"),
            os.environ.get("INBOX_CORE_DATABASE_URL", "").strip(),
        )
    except (ConfigError, SettingsError) as exc:
        parser.error(str(exc))
    asked = [
        {"question": found.question, "answer_contains": list(found.answer_contains)}
        for found in config.smoke_checks
    ]
    print(json.dumps(asked, sort_keys=True))
    return 0


def _check_name(parser: argparse.ArgumentParser) -> int:
    from inbox_core.chatwoot.check_names import CheckNames

    # Stripped as ChatwootSettings.from_env strips it, so the running service
    # proves the name; that is the only setting it needs.
    secret = os.environ.get("INBOX_CORE_TAB_SECRET", "").strip()
    if not secret:
        parser.error("INBOX_CORE_TAB_SECRET is not set")
    print(json.dumps({"name": CheckNames(secret).mint()}))
    return 0


def _report(since: str, until: str, parser: argparse.ArgumentParser) -> int:
    from pathlib import Path

    from inbox_core.chatwoot.report import parse_moment, window_report

    try:
        start, end = parse_moment(since), parse_moment(until)
    except ValueError:
        parser.error("--since and --until must be ISO 8601 moments")
    audit = os.environ.get("INBOX_CORE_AUDIT_PATH", "").strip()
    database = os.environ.get("INBOX_CORE_DATABASE_URL", "").strip()
    if not audit or not database:
        parser.error("INBOX_CORE_AUDIT_PATH and INBOX_CORE_DATABASE_URL are not set")
    print(json.dumps(window_report(Path(audit), database, start, end), sort_keys=True))
    return 0


def _suggest(settings: ChatwootSettings, parser: argparse.ArgumentParser) -> int:
    from inbox_core.chatwoot.app import build_service

    parts = build_service(settings)
    try:
        if parts.suggestion_writer is None:
            parser.error(
                "suggestions need [suggestions] enabled, CHATWOOT_HISTORY_TOKEN and a model"
            )
        print(json.dumps(parts.suggestion_writer.write_due(limit=100).to_dict(), sort_keys=True))
    finally:
        parts.store.close()
    return 0


def _remind(settings: ChatwootSettings, parser: argparse.ArgumentParser) -> int:
    from pathlib import Path

    from sqlalchemy import create_engine

    from inbox_core.alerts import with_operator_alerts
    from inbox_core.chatwoot.app import (
        chatwoot_notifications,
        operator_alert_env,
        operator_alerts,
        running_config,
    )
    from inbox_core.examples.demo import EXAMPLE_DIR
    from inbox_core.notify import run_reminders
    from inbox_core.store.sqlalchemy import SqlAlchemyConversationStore, create_schema

    env = operator_alert_env(os.environ)
    config_path = env.get("INBOX_CORE_CONFIG", "").strip()
    config = with_operator_alerts(
        running_config(Path(config_path or EXAMPLE_DIR / "client.toml"), settings.database_url),
        env,
    )
    notifications = chatwoot_notifications(settings, config, env)
    if notifications is None or not config.notifications.notifies("reminder"):
        parser.error("the configuration's [notifications] has no 'reminder' event")
    engine = create_engine(settings.database_url)
    try:
        create_schema(engine)
        store = SqlAlchemyConversationStore(engine)
        report = run_reminders(
            store, notifications, config, alerts=operator_alerts(config, env, store)
        )
    finally:
        engine.dispose()
    print(json.dumps(report.to_dict(), sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised through main()
    raise SystemExit(main())
