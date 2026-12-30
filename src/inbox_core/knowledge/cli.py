r"""``python -m inbox_core.knowledge sync``: rebuild a knowledge file from its sources.

    python -m inbox_core.knowledge sync --config client.toml --out knowledge.md \
        --summary summary.md

Reads every source in the configuration's ``[knowledge]`` section, merges
them with the hand-written answers first, runs the secret gate and, only if
the gate passes, writes the knowledge file. ``--summary`` writes a Markdown
report (sources read, what was left out, the gate result, and the entries
added, changed and removed against the file that was there) for a pull
request body. A Drive API key, if any, is read from ``GOOGLE_DRIVE_API_KEY``,
and an ``instagram`` source's Graph API token from ``INSTAGRAM_ACCESS_TOKEN``.
Neither is ever printed.
With ``--sources-url`` (or ``KNOWLEDGE_SYNC_SOURCES_URL``) the list of sources
is the one the running service holds in its settings version, read with
``KNOWLEDGE_SYNC_READ_KEY``; a list that cannot be had fails the run and
writes nothing. The tokens and model keys above never go to the service.
``--status`` writes the sync's result as JSON (ids and counts only) for the
console's Knowledge view; ``INSTAGRAM_TOKEN_EXPIRES`` (``YYYY-MM-DD``), if
set, is recorded there as the day that token stops working.

Nothing is written to ``--out`` unless every source was read and the gate
passed, so a failed run leaves the last good knowledge in place. Output names
sources, entries and rules, never fetched text or a matched value.

Exit status: 0 when the file was written or was already current, 1 when the
gate refused the knowledge, 2 when the configuration or a source failed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

import httpx

from inbox_core.config import (
    ClientConfig,
    ConfigError,
    KnowledgeSource,
    load_config,
    read_config_mapping,
)
from inbox_core.knowledge import KnowledgeEntry, WholeKnowledge, parse_markdown_knowledge
from inbox_core.knowledge.gate import Finding, GateError, check
from inbox_core.knowledge.instagram import ACCESS_TOKEN_VARIABLE
from inbox_core.knowledge.remote import (
    READ_KEY_VARIABLE,
    SOURCES_URL_VARIABLE,
    RemoteSources,
    fetch_sources,
)
from inbox_core.knowledge.sources import DRIVE_API_KEY_VARIABLE, make_client, make_sources
from inbox_core.knowledge.sync import (
    Built,
    KnowledgeDiff,
    SourceError,
    SourceRead,
    build,
    diff_entries,
    render,
)

__all__ = ["STATUS_VERSION", "SyncOutcome", "main", "run_sync", "status_json", "summary_markdown"]

GATE_FAILED = 1
FAILED = 2
STATUS_VERSION = 1
"""The version of the sync status file the console reads (:mod:`inbox_core.chatwoot.console`)."""
TOKEN_EXPIRES_VARIABLE = "INSTAGRAM_TOKEN_EXPIRES"  # noqa: S105 - a variable name
"""The day the Instagram token stops working, ``YYYY-MM-DD``, for the console to warn about."""
_DETAIL_LIMIT = 200


@dataclass(frozen=True)
class SyncOutcome:
    """What one sync did, for the summary."""

    reads: tuple[tuple[KnowledgeSource, SourceRead], ...]
    built: Built
    findings: tuple[Finding, ...]
    diff: KnowledgeDiff | None
    """None when the gate refused the knowledge and nothing was compared."""
    sources_version: int | None = None
    """The settings version the source list came from; None when it came from the file."""

    @property
    def passed(self) -> bool:
        """Whether the gate let the knowledge through."""
        return not self.findings


def _previous(out: Path) -> tuple[KnowledgeEntry, ...]:
    if not out.is_file():
        return ()
    try:
        return parse_markdown_knowledge(out.read_text(encoding="utf-8"), out.name)
    except ValueError:
        return ()


def _write_atomically(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
    ) as handle:
        handle.write(text)
        temporary = Path(handle.name)
    temporary.replace(path)


def run_sync(
    config_path: Path,
    out: Path,
    *,
    client: httpx.Client,
    drive_api_key: str | None = None,
    instagram_token: str | None = None,
    completion: Callable[..., Any] | None = None,
    now: datetime | None = None,
    sleep: Callable[[float], None] = time.sleep,
    sources_url: str | None = None,
    sources_key: str | None = None,
) -> SyncOutcome:
    """Read, merge, gate and, if the gate passes, write ``out``.

    With ``sources_url`` the list of sources comes from the running service's
    settings version (``sources_key`` is its read key) in place of the file's
    ``[[knowledge.sources]]``; the file still gives everything else. A list
    that cannot be had fails the sync, never falling back to the file.

    ``now`` (by default the current time) decides, in the organisation's
    ``delivery.timezone``, which events are already over.
    Raises :class:`inbox_core.config.ConfigError`, :class:`SourceError`,
    :class:`GateError` or ValueError when the sync cannot finish; nothing is
    written then. That includes knowledge over ``knowledge.whole_max_tokens``
    for a client that answers from the whole knowledge (``knowledge.answering``).
    """
    remote: RemoteSources | None = None
    if sources_url:
        remote = fetch_sources(client, sources_url, sources_key, sleep=sleep)
        config = _with_sources(config_path, remote)
    else:
        config = load_config(config_path)
    policy = config.knowledge
    if not policy.enabled:
        raise ConfigError(
            [
                "the service's source list has no sources"
                if remote
                else "the configuration has no [[knowledge.sources]]"
            ],
            config_path.name,
        )
    zone = config.delivery.zone
    sources = make_sources(
        policy.sources,
        base=config_path.parent,
        client=client,
        drive_api_key=drive_api_key,
        instagram_token=instagram_token,
        organisation=config.organisation.name,
        zone=zone,
        today=(now or datetime.now(UTC)).astimezone(zone).date(),
        phone_regions=policy.phone_regions,
        completion=completion,
        sleep=sleep,
    )
    reads = tuple((source.config, source.read()) for source in sources)
    built = build(reads)
    findings = tuple(check(built.entries, built.origin, policy))
    version = remote.version if remote else None
    if findings:
        return SyncOutcome(reads, built, findings, None, version)
    policy.check_whole_knowledge(WholeKnowledge(built.entries).tokens)
    text = render(built.entries)
    changes = diff_entries(_previous(out), built.entries)
    current = out.read_text(encoding="utf-8") if out.is_file() else None
    if current != text:
        _write_atomically(out, text)
    return SyncOutcome(reads, built, findings, changes, version)


def _with_sources(config_path: Path, remote: RemoteSources) -> ClientConfig:
    """The file's configuration with the service's source list in place of its own."""
    mapping = dict(read_config_mapping(config_path))
    table = mapping.get("knowledge")
    knowledge = dict(table) if isinstance(table, dict) else {}
    knowledge["sources"] = [dict(entry) for entry in remote.sources]
    mapping["knowledge"] = knowledge
    return ClientConfig.from_mapping(mapping, f"source list of settings version {remote.version}")


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _entry_lines(pairs: Sequence[tuple[str, str]]) -> list[str]:
    return [f"- `{entry_id}` {_cell(title)}" for entry_id, title in pairs]


def summary_markdown(outcome: SyncOutcome) -> str:
    """A Markdown report of a sync, for a pull request body or a job summary."""
    built = outcome.built
    lines = [
        "## Knowledge sync",
        "",
        "| Source | Type | Read | Entries kept | Left out |",
        "|---|---|---|---|---|",
    ]
    for source, read in outcome.reads:
        kept = sum(1 for origin in built.origin.values() if origin == source.id)
        unit = {
            "website": "pages",
            "google_drive": "documents",
            "markdown": "file",
            "instagram": "posts",
        }[source.type]
        lines.append(
            f"| {source.id} | {source.type} | {read.read} {unit} | {kept} | {len(read.skipped)} |"
        )
    where = (
        f"settings version {outcome.sources_version}, the one the console runs"
        if outcome.sources_version is not None
        else "the client file"
    )
    lines += ["", f"Sources read from {where}.", f"{len(built.entries)} entries in total."]
    if built.duplicates:
        lines.append(f"{built.duplicates} synced entries repeated an earlier one and were dropped.")
    lines.append("")
    if outcome.passed:
        lines.append(
            f"**Gate: passed.** No entry looks like a secret or personal data "
            f"({len(built.entries)} checked)."
        )
    else:
        lines.append(
            f"**Gate: failed.** {len(outcome.findings)} finding(s); nothing was written. "
            "Exclude the section or document, or list a value that is public on purpose "
            "in `knowledge.allow`."
        )
        lines.append("")
        lines += [f"- {_cell(finding.describe())}" for finding in outcome.findings]
    if outcome.diff is not None:
        changes = outcome.diff
        for label, pairs in (
            ("Added", changes.added),
            ("Changed", changes.changed),
            ("Removed", changes.removed),
        ):
            lines += ["", f"### {label} ({len(pairs)})"]
            if pairs:
                lines += ["", *_entry_lines(pairs)]
    if built.overridden:
        lines += ["", f"### Replaced by hand-written answers ({len(built.overridden)})", ""]
        lines += [f"- `{entry.id}` ({source_id})" for source_id, entry in built.overridden]
    skipped = [item for _, read in outcome.reads for item in read.skipped]
    if skipped:
        lines += ["", f"### Left out ({len(skipped)})", ""]
        lines += [f"- {item.source_id}: {_cell(item.what)} ({item.reason})" for item in skipped]
    return "\n".join(lines) + "\n"


def status_json(
    outcome: SyncOutcome | None,
    *,
    at: datetime,
    previous: dict[str, Any] | None,
    failure: str = "",
    token_expires: str = "",
) -> dict[str, Any]:
    """What the console shows of the last sync: per source counts and the result.

    Ids and numbers only, never fetched text or a matched value. A sync that
    failed before it read anything keeps the last good per-source counts and
    records the failure beside them.
    """
    stamp = at.astimezone(UTC).replace(microsecond=0).isoformat()
    if outcome is None:
        old = previous or {}
        return {
            "version": STATUS_VERSION,
            "at": stamp,
            "result": "failed",
            "detail": failure[:_DETAIL_LIMIT],
            "sources": old.get("sources", []),
            "token_expires": old.get("token_expires", {}),
        }
    refused: dict[str, int] = {}
    for finding in outcome.findings:
        refused[finding.source_id] = refused.get(finding.source_id, 0) + 1
    sources = [
        {
            "id": source.id,
            "type": source.type,
            "read": read.read,
            "entries": sum(1 for origin in outcome.built.origin.values() if origin == source.id),
            "left_out": len(read.skipped),
            "refused": refused.get(source.id, 0),
        }
        for source, read in outcome.reads
    ]
    expires = {
        source.id: token_expires for source, _ in outcome.reads if source.type == "instagram"
    }
    return {
        "version": STATUS_VERSION,
        "at": stamp,
        "result": "ok" if outcome.passed else "gate_refused",
        "detail": "",
        "sources": sources,
        "token_expires": expires if token_expires else {},
    }


def _write_status(path: Path, status: dict[str, Any]) -> None:
    _write_atomically(path, json.dumps(status, sort_keys=True, indent=2) + "\n")


def _previous_status(path: Path) -> dict[str, Any] | None:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m inbox_core.knowledge",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    sync = commands.add_parser("sync", help="rebuild a knowledge file from its sources")
    sync.add_argument("--config", required=True, type=Path, help="the client configuration")
    sync.add_argument("--out", required=True, type=Path, help="the knowledge file to write")
    sync.add_argument("--summary", type=Path, default=None, help="write a Markdown report here")
    sync.add_argument(
        "--sources-url",
        default=None,
        help=(
            "read the list of sources from the running service at this address, with the "
            f"read key in {READ_KEY_VARIABLE}, in place of the file's own; "
            f"defaults to {SOURCES_URL_VARIABLE}"
        ),
    )
    sync.add_argument(
        "--status",
        type=Path,
        default=None,
        help="write the sync's result here as JSON, for the console's Knowledge view",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    client: httpx.Client | None = None,
    environ: dict[str, str] | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    sleep: Callable[[float], None] = time.sleep,
    completion: Callable[..., Any] | None = None,
    now: datetime | None = None,
) -> int:
    """Run the command line. Returns the exit status."""
    args = _parser().parse_args(argv)
    out_stream = stdout or sys.stdout
    err_stream = stderr or sys.stderr
    environment = os.environ if environ is None else environ
    api_key = environment.get(DRIVE_API_KEY_VARIABLE, "").strip() or None
    token = environment.get(ACCESS_TOKEN_VARIABLE, "").strip() or None
    sources_url = (args.sources_url or environment.get(SOURCES_URL_VARIABLE, "")).strip() or None
    sources_key = environment.get(READ_KEY_VARIABLE, "").strip() or None
    owned = client is None
    http = client or make_client()
    try:
        outcome = run_sync(
            args.config,
            args.out,
            client=http,
            drive_api_key=api_key,
            instagram_token=token,
            completion=completion,
            now=now,
            sleep=sleep,
            sources_url=sources_url,
            sources_key=sources_key,
        )
    except (ConfigError, SourceError, GateError, ValueError) as exc:
        if args.status is not None:
            _write_status(
                args.status,
                status_json(
                    None,
                    at=now or datetime.now(UTC),
                    previous=_previous_status(args.status),
                    failure=str(exc),
                ),
            )
        print(f"knowledge sync failed: {exc}", file=err_stream)
        print("nothing was written", file=err_stream)
        return FAILED
    finally:
        if owned:
            http.close()
    if args.status is not None:
        _write_status(
            args.status,
            status_json(
                outcome,
                at=now or datetime.now(UTC),
                previous=None,
                token_expires=environment.get(TOKEN_EXPIRES_VARIABLE, "").strip(),
            ),
        )
    report = summary_markdown(outcome)
    if args.summary is not None:
        _write_atomically(args.summary, report)
    for source, read in outcome.reads:
        print(
            f"{source.id}: read {read.read}, {len(read.entries)} entries, "
            f"{len(read.skipped)} left out",
            file=out_stream,
        )
    if not outcome.passed:
        print("gate failed; nothing was written:", file=err_stream)
        for finding in outcome.findings:
            print(f"  {finding.describe()}", file=err_stream)
        return GATE_FAILED
    changes = outcome.diff
    assert changes is not None  # noqa: S101 - a passed gate always compares
    print(
        f"gate passed; {len(outcome.built.entries)} entries written to {args.out}: "
        f"{len(changes.added)} added, {len(changes.changed)} changed, "
        f"{len(changes.removed)} removed",
        file=out_stream,
    )
    return 0
