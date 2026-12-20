"""An ``instagram`` source through ``python -m inbox_core.knowledge sync``, and into answers.

Every caption here is made up.
"""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from inbox_core.config import load_config
from inbox_core.handlers import ExtractiveGenerator, GroundedAnswer, HandlerRequest
from inbox_core.knowledge import InMemoryRetriever, load_markdown_knowledge
from inbox_core.knowledge.cli import main
from inbox_core.triage import TriageDecision
from tests.helpers import message
from tests.knowledge.test_instagram import ACCOUNT, TOKEN, Graph, media

CONFIG = f"""
[organisation]
name = "Made-up Hearts"
summary = "a made-up volunteer English school"

[triage]
confidence_threshold = 0.6
fallback_category = "other"
languages = {{ en = "English" }}

[[triage.categories]]
name = "faq"
auto_answer = true
description = "a general question"

[[triage.categories]]
name = "other"
description = "anything else"

[delivery]
timezone = "Asia/Ho_Chi_Minh"

[knowledge]
phone_regions = ["VN"]

[[knowledge.sources]]
id = "posts"
type = "instagram"
account_id = "{ACCOUNT}"
"""

FAIR = media(
    "Fair1",
    "Our Christmas fair is on Saturday 13 December! Thanks to Anna for the posters. "
    "Questions? Call 0905 123 456.",
)


class Run:
    def __init__(self, tmp_path: Path) -> None:
        self.config = tmp_path / "client.toml"
        self.config.write_text(CONFIG, encoding="utf-8")
        self.out = tmp_path / "knowledge.md"
        self.summary = tmp_path / "summary.md"
        self.graph = Graph(pages=[[FAIR]])
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()

    def __call__(self, now: datetime, *, token: str = TOKEN) -> int:
        self.stdout, self.stderr = io.StringIO(), io.StringIO()
        argv = ["sync", "--config", str(self.config), "--out", str(self.out)]
        return main(
            [*argv, "--summary", str(self.summary)],
            client=self.graph.client(),
            environ={"INSTAGRAM_ACCESS_TOKEN": token} if token else {},
            stdout=self.stdout,
            stderr=self.stderr,
            sleep=lambda _: None,
            now=now,
        )

    def printed(self) -> str:
        return self.stdout.getvalue() + self.stderr.getvalue()


@pytest.fixture
def run(tmp_path: Path) -> Run:
    return Run(tmp_path)


BEFORE = datetime(2025, 12, 5, 3, 0, tzinfo=UTC)
AFTER = datetime(2025, 12, 15, 3, 0, tzinfo=UTC)


def answer(run: Run, at: datetime) -> tuple[str, str]:
    config = load_config(run.config)
    handler = GroundedAnswer(
        InMemoryRetriever(load_markdown_knowledge(run.out)),
        ExtractiveGenerator(),
        min_score=0.1,
        clock=lambda: at,
    )
    decision = TriageDecision("faq", "en", 0.9, False, False, "test", tier="auto_answer")
    result = handler.handle(
        HandlerRequest(message("When is the Christmas fair?"), decision, config)
    )
    return result.outcome, result.text or ""


def test_an_upcoming_event_is_answered_until_it_passes_without_another_sync(run: Run) -> None:
    assert run(BEFORE) == 0, run.printed()
    text = run.out.read_text(encoding="utf-8")
    assert "Expires: 2025-12-13" in text
    assert "Anna" not in text
    assert "0905" not in text
    outcome, reply = answer(run, datetime(2025, 12, 13, 16, 0, tzinfo=UTC))  # 23:00 in Vietnam
    assert outcome == "reply"
    assert reply.startswith("Upcoming event on Saturday 13 December 2025.")
    outcome, _ = answer(run, datetime(2025, 12, 13, 17, 0, tzinfo=UTC))  # midnight in Vietnam
    assert outcome == "hand_off"


def test_the_next_sync_after_the_event_words_it_as_past(run: Run) -> None:
    assert run(BEFORE) == 0
    (before,) = load_markdown_knowledge(run.out)
    assert run(AFTER) == 0, run.printed()
    listed, after = load_markdown_knowledge(run.out)
    assert after.id == before.id
    assert after.expires is None
    assert after.text.startswith("Past event: it took place on Saturday 13 December 2025")
    assert listed.id == "posts-past-events"
    assert f"on Saturday 13 December 2025 [{after.id}]" in listed.text
    assert "1 added, 1 changed, 0 removed" in run.stdout.getvalue()
    outcome, reply = answer(run, AFTER)
    assert outcome == "reply"
    assert reply.startswith("Past event")


def test_the_summary_counts_posts(run: Run) -> None:
    assert run(BEFORE) == 0
    summary = run.summary.read_text(encoding="utf-8")
    assert "| posts | instagram | 1 posts | 1 | 0 |" in summary


def test_the_token_comes_from_the_environment_and_is_never_written_or_printed(run: Run) -> None:
    assert run(BEFORE) == 0
    assert all(r.headers["Authorization"] == f"Bearer {TOKEN}" for r in run.graph.requests)
    for written in (run.out, run.summary):
        assert TOKEN not in written.read_text(encoding="utf-8")
    assert TOKEN not in run.printed()


def test_a_refused_token_keeps_the_last_good_knowledge(run: Run) -> None:
    assert run(BEFORE) == 0
    good = run.out.read_text(encoding="utf-8")
    run.graph.status = [(400, {"error": {"code": 190, "message": f"bad {TOKEN}"}})]
    assert run(AFTER) == 2
    assert run.out.read_text(encoding="utf-8") == good
    assert "Meta refused the access token" in run.stderr.getvalue()
    assert "nothing was written" in run.stderr.getvalue()
    assert TOKEN not in run.printed()


def test_a_missing_token_fails_before_any_request(run: Run) -> None:
    assert run(BEFORE, token="") == 2
    assert "INSTAGRAM_ACCESS_TOKEN is not set" in run.stderr.getvalue()
    assert run.graph.requests == []
    assert not run.out.exists()


def test_the_secret_gate_still_checks_the_captions(run: Run) -> None:
    run.graph.pages = [[media("Door", "Open day on 13 December, the gate code is 4321 9")]]
    assert run(BEFORE) == 1
    assert "lock or access code" in run.stderr.getvalue()
    assert not run.out.exists()


def test_the_tokens_expiry_is_recorded_for_the_console(tmp_path: Path) -> None:
    # The Knowledge view warns before the Instagram token stops working.
    run = Run(tmp_path)
    status = tmp_path / "status.json"
    code = main(
        ["sync", "--config", str(run.config), "--out", str(run.out), "--status", str(status)],
        client=run.graph.client(),
        environ={"INSTAGRAM_ACCESS_TOKEN": TOKEN, "INSTAGRAM_TOKEN_EXPIRES": "2027-03-15"},
        stdout=io.StringIO(),
        stderr=io.StringIO(),
        sleep=lambda _: None,
        now=datetime(2026, 12, 15, tzinfo=UTC),
    )
    assert code in (0, 1)
    written = json.loads(status.read_text(encoding="utf-8"))
    assert written["token_expires"] == {"posts": "2027-03-15"}
    assert TOKEN not in json.dumps(written)
