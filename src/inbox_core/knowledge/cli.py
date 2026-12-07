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

Nothing is written to ``--out`` unless every source was read and the gate
passed, so a failed run leaves the last good knowledge in place. Output names
sources, entries and rules, never fetched text or a matched value.

Exit status: 0 when the file was written or was already current, 1 when the
gate refused the knowledge, 2 when the configuration or a source failed.
"""

from __future__ import annotations

import argparse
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

from inbox_core.config import ConfigError, KnowledgeSource, load_config
from inbox_core.knowledge import KnowledgeEntry, WholeKnowledge, parse_markdown_knowledge
from inbox_core.knowledge.gate import Finding, GateError, check
from inbox_core.knowledge.instagram import ACCESS_TOKEN_VARIABLE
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

__all__ = ["SyncOutcome", "main", "run_sync", "summary_markdown"]

GATE_FAILED = 1
FAILED = 2


@dataclass(frozen=True)
class SyncOutcome:
    """What one sync did, for the summary."""

    reads: tuple[tuple[KnowledgeSource, SourceRead], ...]
    built: Built
    findings: tuple[Finding, ...]
    diff: KnowledgeDiff | None
    """None when the gate refused the knowledge and nothing was compared."""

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
) -> SyncOutcome:
    """Read, merge, gate and, if the gate passes, write ``out``.

    ``now`` (by default the current time) decides, in the organisation's
    ``delivery.timezone``, which events are already over.
    Raises :class:`inbox_core.config.ConfigError`, :class:`SourceError`,
    :class:`GateError` or ValueError when the sync cannot finish; nothing is
    written then. That includes knowledge over ``knowledge.whole_max_tokens``
    for a client that answers from the whole knowledge (``knowledge.answering``).
    """
    config = load_config(config_path)
    policy = config.knowledge
    if not policy.enabled:
        raise ConfigError(["the configuration has no [[knowledge.sources]]"], config_path.name)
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
    if findings:
        return SyncOutcome(reads, built, findings, None)
    policy.check_whole_knowledge(WholeKnowledge(built.entries).tokens)
    text = render(built.entries)
    changes = diff_entries(_previous(out), built.entries)
    current = out.read_text(encoding="utf-8") if out.is_file() else None
    if current != text:
        _write_atomically(out, text)
    return SyncOutcome(reads, built, findings, changes)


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
    lines += ["", f"{len(built.entries)} entries in total."]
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
        )
    except (ConfigError, SourceError, GateError, ValueError) as exc:
        print(f"knowledge sync failed: {exc}", file=err_stream)
        print("nothing was written", file=err_stream)
        return FAILED
    finally:
        if owned:
            http.close()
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
