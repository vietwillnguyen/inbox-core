"""Uptime checks of client addresses run outside this public repository.

Source: the plan's rule that a client's address is never in a workflow, because the
repository's Actions logs are public.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))


def test_no_workflow_reads_a_client_list_or_a_client_address() -> None:
    """A workflow that read `clients/<name>/hosting.toml` or a tab host would be public."""
    offending = [
        f"{path.name}: {line.strip()}"
        for path in WORKFLOWS
        for line in path.read_text().splitlines()
        if re.search(
            r"hosting\.toml|clients/[a-z]|tab\.host|CLIENT_URLS|CLIENT_ADDRESSES|uptime/hosted",
            line,
        )
        and not line.lstrip().startswith("#")
    ]
    assert offending == []


def test_the_one_uptime_workflow_checks_the_demo_only() -> None:
    """The workflow's addresses come from a variable the demo's owner sets, and its docs say so."""
    text = (ROOT / ".github" / "workflows" / "uptime.yml").read_text()
    assert "UPTIME_URLS" in text
    assert "demo" in text.splitlines()[2].lower()


def test_the_hosting_docs_say_where_client_uptime_runs() -> None:
    """docs/hosted.md names the rule so nobody adds a client's address to the variable."""
    text = (ROOT / "docs" / "hosted.md").read_text()
    assert "outside this repository" in text
    assert "UPTIME_URLS" in text
