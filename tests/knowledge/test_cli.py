"""``python -m inbox_core.knowledge sync`` end to end, on recorded responses."""

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path

import pytest

from inbox_core.knowledge import InMemoryRetriever, load_markdown_knowledge
from inbox_core.knowledge.cli import main
from tests.knowledge.recorded import (
    FAQ_ID,
    FIXTURES,
    FOLDER_ID,
    GUIDE_ID,
    SITE,
    Recorded,
    drive_public_routes,
    merged,
    site_routes,
)

CONFIG = f"""
[organisation]
name = "Harbourlight Learning Circle"
summary = "a made-up volunteer reading club"

[triage]
confidence_threshold = 0.6
fallback_category = "other"
languages = {{ en = "English", vi = "Vietnamese" }}

[[triage.categories]]
name = "faq"
auto_answer = true
description = "a general question"

[[triage.categories]]
name = "other"
description = "anything else"

[knowledge]
phone_regions = ["VN", "US"]
allow = ["hello@example.org"]

[[knowledge.sources]]
id = "site"
type = "website"
url = "{SITE}"
exclude = ["/careers/*"]
exclude_sections = ["(?i)donation"]

[[knowledge.sources]]
id = "public-docs"
type = "google_drive"
folder = "https://drive.google.com/drive/folders/{FOLDER_ID}?usp=sharing"
exclude = ["Internal FAQ and Onboarding"]
link_to_source = false

[[knowledge.sources]]
id = "answers"
type = "markdown"
path = "knowledge/answers.md"
"""


def no_sleep(_: float) -> None:
    return None


class Run:
    def __init__(self, tmp_path: Path) -> None:
        self.dir = tmp_path
        self.config = tmp_path / "client.toml"
        self.config.write_text(CONFIG, encoding="utf-8")
        (tmp_path / "knowledge").mkdir()
        shutil.copy(FIXTURES / "answers.md", tmp_path / "knowledge" / "answers.md")
        self.out = tmp_path / "knowledge.md"
        self.summary = tmp_path / "summary.md"
        self.recorded = Recorded(merged(site_routes(), drive_public_routes()))
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()

    def __call__(self, *extra: str, environ: dict[str, str] | None = None) -> int:
        self.stdout, self.stderr = io.StringIO(), io.StringIO()
        argv = ["sync", "--config", str(self.config), "--out", str(self.out)]
        argv += ["--summary", str(self.summary), *extra]
        return main(
            argv,
            client=self.recorded.client(),
            environ=environ or {},
            stdout=self.stdout,
            stderr=self.stderr,
            sleep=no_sleep,
        )


@pytest.fixture
def run(tmp_path: Path) -> Run:
    return Run(tmp_path)


def test_a_sync_writes_a_file_the_loader_reads_and_the_retriever_answers_from(run: Run) -> None:
    assert run() == 0, run.stderr.getvalue()
    entries = load_markdown_knowledge(run.out)
    retriever = InMemoryRetriever(entries)

    def best(question: str) -> str:
        return retriever.search(question, limit=1)[0].entry.title

    assert best("Do parents need to stay during the class?") == (
        "Do parents need to stay during class?"
    )
    assert best("how much does it cost to join") == "Is there a cost?"
    assert best("lop hoc tieng anh") == "Học tiếng Anh"
    assert best("what should volunteers do after class") == "After class"
    # Hand-written answers come first and replace the synced one with their title.
    assert [e.id for e in entries[:2]] == ["HLC-01", "HLC-02"]
    assert sum(e.title == "Is there a cost?" for e in entries) == 1
    text = run.out.read_text(encoding="utf-8")
    assert "Bank transfer" not in text
    assert "Volunteer roles" not in text
    assert "staff room" not in text
    assert not any(FAQ_ID in url for url in run.recorded.urls)
    assert "gate passed" in run.stdout.getvalue()


def test_the_summary_reports_sources_gate_and_changes(run: Run) -> None:
    assert run() == 0
    summary = run.summary.read_text(encoding="utf-8")
    assert "| site | website | 2 pages |" in summary
    assert "| public-docs | google_drive | 1 documents |" in summary
    assert "| answers | markdown | 1 file | 2 | 0 |" in summary
    assert "**Gate: passed.**" in summary
    assert "### Added (" in summary
    assert "### Removed (0)" in summary
    assert "### Replaced by hand-written answers (1)" in summary
    assert "- public-docs: Internal FAQ and Onboarding (excluded)" in summary
    assert "- site: /careers/ (excluded)" in summary


def test_a_second_run_with_nothing_changed_rewrites_nothing(run: Run) -> None:
    assert run() == 0
    first = run.out.stat().st_mtime_ns
    assert run() == 0
    assert run.out.stat().st_mtime_ns == first
    assert "0 added, 0 changed, 0 removed" in run.stdout.getvalue()


def test_a_deleted_page_disappears_and_is_reported_removed(run: Run) -> None:
    assert run() == 0
    before = {e.id: e for e in load_markdown_knowledge(run.out)}
    sitemap = (FIXTURES / "site" / "sitemap.xml").read_text(encoding="utf-8")
    kept = [line for line in sitemap.splitlines() if "/about-us/" not in line]
    run.recorded.routes[f"{SITE}/sitemap.xml"] = (200, "\n".join(kept).encode())
    assert run() == 0
    after = {e.id: e for e in load_markdown_knowledge(run.out)}
    gone = [e for e in before.values() if e.url == f"{SITE}/about-us/"]
    assert gone
    assert all(e.id not in after for e in gone)
    summary = run.summary.read_text(encoding="utf-8")
    assert f"### Removed ({len(gone)})" in summary
    assert "Do parents need to stay during class?" in summary


def test_a_secret_blocks_the_sync_and_keeps_the_last_good_file(run: Run) -> None:
    assert run() == 0
    good = run.out.read_bytes()
    run.recorded.routes.update(drive_public_routes("drive/guide-with-secrets.md"))
    assert run() == 1
    assert run.out.read_bytes() == good
    errors = run.stderr.getvalue()
    assert "gate failed; nothing was written" in errors
    assert "source 'public-docs'" in errors
    assert "Important notice" not in errors
    assert "lock or access code" in errors
    assert "phone number" in errors
    summary = run.summary.read_text(encoding="utf-8")
    assert "**Gate: failed.**" in summary
    for value in ("4-1-7-2", "0912", "345 678"):
        assert value not in errors
        assert value not in run.stdout.getvalue()
        assert value not in summary


def test_a_secret_in_a_bold_heading_is_never_printed(run: Run) -> None:
    run.recorded.routes.update(drive_public_routes("drive/guide-with-secret-heading.md"))
    assert run() == 1
    errors = run.stderr.getvalue()
    assert "source 'public-docs', entry public-docs-" in errors
    assert "lock or access code" in errors
    summary = run.summary.read_text(encoding="utf-8")
    for value in ("4821", "Gate code"):
        assert value not in errors
        assert value not in run.stdout.getvalue()
        assert value not in summary


def test_a_secret_in_a_hand_written_answer_blocks_too(run: Run) -> None:
    answers = run.dir / "knowledge" / "answers.md"
    answers.write_text(
        answers.read_text(encoding="utf-8")
        + "\n## HLC-03 Contact\nEmail me at someone@example.org.\n",
        encoding="utf-8",
    )
    assert run() == 1
    assert not run.out.exists()
    assert "source 'answers', entry HLC-03: email address" in run.stderr.getvalue()


def test_a_failing_source_writes_nothing(run: Run) -> None:
    del run.recorded.routes[f"{SITE}/sitemap.xml"]
    assert run() == 2
    assert not run.out.exists()
    assert not run.summary.exists()
    assert "source 'site': the sitemap answered HTTP 404" in run.stderr.getvalue()
    assert "nothing was written" in run.stderr.getvalue()


def test_a_configuration_without_sources_fails(run: Run) -> None:
    run.config.write_text(CONFIG.split("[knowledge]")[0], encoding="utf-8")
    assert run() == 2
    assert "no [[knowledge.sources]]" in run.stderr.getvalue()


def test_an_invalid_configuration_fails(run: Run) -> None:
    run.config.write_text(CONFIG.replace('type = "markdown"', 'type = "rss"'), encoding="utf-8")
    assert run() == 2
    assert "unknown type 'rss'" in run.stderr.getvalue()


def test_the_drive_api_key_comes_from_the_environment_and_is_never_printed(run: Run) -> None:
    key = "fake-drive-key"
    assert run(environ={"GOOGLE_DRIVE_API_KEY": key}) == 2
    assert all(r.headers.get("X-Goog-Api-Key") in (None, key) for r in run.recorded.requests)
    assert any(r.headers.get("X-Goog-Api-Key") == key for r in run.recorded.requests)
    assert key not in run.stderr.getvalue()
    assert "the folder listing answered HTTP 404" in run.stderr.getvalue()


def test_the_guide_document_id_is_the_entry_key(run: Run) -> None:
    assert run() == 0
    assert f"https://docs.google.com/document/d/{GUIDE_ID}/export?format=md" in run.recorded.urls


def test_an_unreadable_previous_file_is_replaced_and_everything_counts_as_added(run: Run) -> None:
    run.out.write_text("not a knowledge file", encoding="utf-8")
    assert run() == 0
    entries = load_markdown_knowledge(run.out)
    assert f"{len(entries)} added, 0 changed, 0 removed" in run.stdout.getvalue()


def test_knowledge_too_large_to_answer_from_whole_writes_nothing(run: Run) -> None:
    whole = '[knowledge]\nanswering = "whole"\nwhole_max_tokens = 50\n'
    run.config.write_text(CONFIG.replace("[knowledge]\n", whole), encoding="utf-8")
    assert run() == 2
    assert not run.out.exists()
    errors = run.stderr.getvalue()
    assert "over knowledge.whole_max_tokens (50)" in errors
    assert "nothing was written" in errors


def test_knowledge_within_the_limit_is_written_as_before(run: Run) -> None:
    run.config.write_text(
        CONFIG.replace("[knowledge]\n", '[knowledge]\nanswering = "whole"\n'), encoding="utf-8"
    )
    assert run() == 0
    assert load_markdown_knowledge(run.out)


def status_of(run: Run) -> dict[str, object]:
    found: dict[str, object] = json.loads((run.dir / "status.json").read_text(encoding="utf-8"))
    return found


def test_a_sync_writes_the_result_the_console_shows(run: Run) -> None:
    # The console's Knowledge view reads this file: per source, ids and counts only.
    assert run("--status", str(run.dir / "status.json")) == 0
    status = status_of(run)
    assert (status["version"], status["result"], status["detail"]) == (1, "ok", "")
    assert isinstance(status["at"], str)
    sources = {s["id"]: s for s in status["sources"]}  # type: ignore[attr-defined]
    assert sources["site"]["type"] == "website"
    assert (sources["site"]["read"], sources["site"]["left_out"]) == (2, 4)
    # The same figures the pull request's summary reports.
    assert "| site | website | 2 pages |" in run.summary.read_text(encoding="utf-8")
    assert run.summary.read_text(encoding="utf-8").count("(excluded)") >= 1
    assert sources["answers"]["entries"] == 2
    assert all(s["refused"] == 0 for s in sources.values())
    assert status["token_expires"] == {}


def test_a_refused_sync_counts_what_the_gate_refused_per_source(run: Run) -> None:
    run.recorded.routes.update(drive_public_routes("drive/guide-with-secrets.md"))
    assert run("--status", str(run.dir / "status.json")) == 1
    status = status_of(run)
    assert status["result"] == "gate_refused"
    sources = {s["id"]: s for s in status["sources"]}  # type: ignore[attr-defined]
    assert sources["public-docs"]["refused"] == 2
    assert sources["site"]["refused"] == 0
    assert "4-1-7-2" not in json.dumps(status)


def test_a_failed_sync_keeps_the_last_good_counts_and_says_why(run: Run) -> None:
    status_file = str(run.dir / "status.json")
    assert run("--status", status_file) == 0
    good = {s["id"]: s for s in status_of(run)["sources"]}  # type: ignore[attr-defined]
    del run.recorded.routes[f"{SITE}/sitemap.xml"]
    assert run("--status", status_file) == 2
    status = status_of(run)
    assert status["result"] == "failed"
    assert status["detail"] == "source 'site': the sitemap answered HTTP 404"
    assert {s["id"]: s for s in status["sources"]} == good  # type: ignore[attr-defined]
