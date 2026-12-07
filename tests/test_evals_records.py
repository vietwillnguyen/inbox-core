"""``--records``: one JSON line per golden case, driven offline through a fake completion."""

from __future__ import annotations

import importlib.metadata
import io
import json
import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from inbox_core.evals import records
from inbox_core.evals.cli import main
from inbox_core.evals.golden import GoldenCase
from inbox_core.evals.records import RecordingRetriever, UsageMeter, groundedness_record
from inbox_core.evals.runners import GroundednessCase
from inbox_core.handlers import ExtractiveGenerator, GroundedAnswer
from inbox_core.knowledge import InMemoryRetriever, KnowledgeEntry
from tests.test_evals import GOLDEN
from tests.test_evals_cli import (
    CASES,
    PHRASE_KNOWLEDGE,
    FakeCompletion,
    RejectingCompletion,
    base,
    files,
)
from tests.test_handlers import request

__all__ = ["files"]  # the fixture, imported so pytest finds it here

ANSWERABLE = 2


class Metered(FakeCompletion):
    """A perfect model whose responses carry token usage and whose judge gives a reason."""

    def __call__(self, **kwargs: Any) -> dict[str, Any]:
        response = super().__call__(**kwargs)
        content = response["choices"][0]["message"]["content"]
        if kwargs["messages"][0]["content"].startswith("You are grading"):
            verdict = json.loads(content)
            verdict["reasoning"] = "The reply states the Saturday opening time from the context."
            response["choices"][0]["message"]["content"] = json.dumps(verdict)
        response["usage"] = {"prompt_tokens": 100, "completion_tokens": 7}
        return response


def run(argv: list[str], fake: FakeCompletion) -> int:
    return main(argv, completion=fake, sleep=lambda _: None, stdout=io.StringIO())


def read(path: Path) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """The run header, and the case records by id."""
    lines: list[dict[str, Any]] = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
    ]
    assert lines[0]["type"] == "run"
    assert all(line["type"] == "case" for line in lines[1:])
    return lines[0], {line["id"]: line for line in lines[1:]}


class TestTriageRecords:
    def test_one_line_per_case_after_a_run_header(
        self, files: dict[str, Path], tmp_path: Path
    ) -> None:
        path = tmp_path / "out" / "triage.jsonl"
        assert run([*base(files, "triage"), "--records", str(path)], Metered()) == 0
        header, records = read(path)
        assert header["command"] == "triage"
        assert header["model"] == "gemini/gemini-3.5-flash-lite"
        assert header["golden_set"] == "golden.toml"
        assert header["cases"] == CASES
        assert header["records_version"] == 1
        assert "inbox_core_commit" in header
        assert "started_at" in header
        assert set(records) == {case["id"] for case in tomllib.loads(GOLDEN)["cases"]}

    def test_a_record_holds_the_case_the_prediction_and_its_cost(
        self, files: dict[str, Path], tmp_path: Path
    ) -> None:
        path = tmp_path / "triage.jsonl"
        run([*base(files, "triage"), "--records", str(path)], Metered())
        refund = read(path)[1]["refund-en"]
        assert refund["text"] == "I want my money back"
        assert refund["language"] == "en"
        assert refund["expected"]["category"] == "refund"
        assert refund["expected"]["tier"] == "needs_executive"
        assert refund["expected"]["mentions_money"] is True
        assert refund["predicted"] == {
            "category": "refund",
            "tier": "needs_executive",
            "language": "en",
            "confidence": 0.95,
            "asks_for_human": False,
            "mentions_money": True,
            "asks_listed_price": False,
        }
        assert refund["correct"] == {"category": True, "tier": True, "language": True}
        assert refund["missed_executive"] is False
        assert refund["error"] is None
        assert refund["calls"] == 1
        assert refund["prompt_tokens"] == 100
        assert refund["completion_tokens"] == 7
        assert isinstance(refund["latency_ms"], int)

    def test_a_miss_is_marked(self, files: dict[str, Path], tmp_path: Path) -> None:
        path = tmp_path / "triage.jsonl"
        assert run([*base(files, "triage"), "--records", str(path)], Metered({"refund-en"})) == 1
        refund = read(path)[1]["refund-en"]
        assert refund["predicted"]["category"] == "faq"
        assert refund["correct"]["category"] is False
        assert refund["correct"]["tier"] is False
        assert refund["missed_executive"] is True

    def test_an_unclassified_case_keeps_its_redacted_reason(
        self, files: dict[str, Path], tmp_path: Path
    ) -> None:
        path = tmp_path / "triage.jsonl"
        run([*base(files, "triage"), "--records", str(path)], RejectingCompletion({"refund-en"}))
        dumped = path.read_text(encoding="utf-8")
        refund = read(path)[1]["refund-en"]
        assert refund["predicted"] is None
        assert refund["correct"] is None
        assert refund["missed_executive"] is True, "unclassified counts as missed, as in the gate"
        assert "API_KEY_SERVICE_BLOCKED" in refund["error"]
        assert "AIzaSy" not in dumped

    def test_without_the_flag_nothing_else_is_written(
        self, files: dict[str, Path], tmp_path: Path
    ) -> None:
        out = tmp_path / "triage.json"
        run([*base(files, "triage"), "--out", str(out)], Metered())
        assert sorted(p.name for p in tmp_path.iterdir()) == sorted(
            ["triage.json", "client.toml", "golden.toml", "knowledge.md"]
        )


class TestGroundednessRecords:
    def records(
        self, files: dict[str, Path], tmp_path: Path, *extra: str
    ) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        path = tmp_path / "grounded.jsonl"
        run(
            [
                *base(files, "groundedness"),
                "--knowledge",
                str(files["knowledge"]),
                "--records",
                str(path),
                *extra,
            ],
            Metered(),
        )
        return read(path)

    def test_an_answer_with_its_sources_and_the_judges_reason(
        self, files: dict[str, Path], tmp_path: Path
    ) -> None:
        header, records = self.records(files, tmp_path, "--min-score", "0.1")
        assert header["command"] == "groundedness"
        assert header["judge_model"] == "gemini/gemini-3.5-flash"
        assert header["min_score"] == 0.1
        assert header["knowledge_entries"] == 1
        assert header["cases"] == ANSWERABLE
        assert set(records) == {"faq-en", "faq-es"}
        faq = records["faq-es"]
        assert faq["subject"] == "Horario"
        assert faq["outcome"] == "passed"
        assert faq["reason"] == ""
        assert faq["answer"] == "We open at 9am on Saturdays."
        assert faq["expected"]["must_mention"] == ["abre a las 9"]
        assert faq["retrieved"][0]["id"] == "KB-01"
        assert faq["retrieved"][0]["used"] is True
        assert faq["retrieved"][0]["score"] > 0.1
        assert faq["judge"]["passes"] is True
        assert faq["judge"]["mentioned"] == {"abre a las 9": True}
        assert faq["judge"]["reasoning"].startswith("The reply states")
        assert faq["calls"] == 2, "one answer and one judge call"
        assert faq["prompt_tokens"] == 200

    def test_a_refusal_keeps_its_reason_and_the_near_misses(
        self, files: dict[str, Path], tmp_path: Path
    ) -> None:
        _, records = self.records(files, tmp_path, "--min-score", "99")
        faq = records["faq-es"]
        assert faq["outcome"] == "refused"
        assert faq["answer"] is None
        assert faq["judge"] is None
        assert faq["reason"] == "no knowledge entry scored at least 99.00"
        assert faq["retrieved"][0]["id"] == "KB-01"
        assert faq["retrieved"][0]["used"] is False
        assert faq["retrieved"][0]["phrase_match"] is False
        assert faq["calls"] == 0
        assert faq["checks"] == [], "no reply, so no post-check ran"

    def test_an_answer_records_the_pipelines_post_checks(
        self, files: dict[str, Path], tmp_path: Path
    ) -> None:
        _, records = self.records(files, tmp_path, "--min-score", "0.1")
        assert records["faq-en"]["checks"] == ["payments:none", "prices:none"]

    def test_an_invented_price_shows_in_the_checks_the_pipeline_would_hand_off_on(
        self, files: dict[str, Path], tmp_path: Path
    ) -> None:
        class Invents(Metered):
            def __call__(self, **kwargs: Any) -> dict[str, Any]:
                response = super().__call__(**kwargs)
                grading = kwargs["messages"][0]["content"].startswith("You are grading")
                if "response_format" not in kwargs and not grading:
                    response["choices"][0]["message"]["content"] = "A tune-up costs $60."
                return response

        path = tmp_path / "grounded.jsonl"
        argv = [*base(files, "groundedness"), "--knowledge", str(files["knowledge"])]
        run([*argv, "--records", str(path), "--min-score", "0.1"], Invents())
        assert read(path)[1]["faq-en"]["checks"] == ["payments:none", "prices:unstated"]

    def test_a_phrase_match_below_the_minimum_score_is_marked_used(
        self, files: dict[str, Path], tmp_path: Path
    ) -> None:
        files["knowledge"].write_text(PHRASE_KNOWLEDGE, encoding="utf-8")
        _, records = self.records(files, tmp_path, "--min-score", "99")
        faq = records["faq-en"]
        assert faq["outcome"] == "passed"
        assert faq["retrieved"][0]["score"] < 99
        assert faq["retrieved"][0]["phrase_match"] is True
        assert faq["retrieved"][0]["used"] is True


def test_only_the_passages_the_answer_was_written_from_are_marked_used() -> None:
    entries = (
        KnowledgeEntry("KB-01", "Saturday opening", "We open at 9am on Saturday."),
        KnowledgeEntry("KB-02", "Saturday classes", "Saturday classes start at 10am."),
        KnowledgeEntry("KB-03", "Saturday parking", "Parking is free on Saturday."),
    )
    retriever = RecordingRetriever(InMemoryRetriever(entries))
    handler = GroundedAnswer(retriever, ExtractiveGenerator(), min_score=0.01, limit=1)
    result = handler.handle(request("What happens on Saturday?"))
    assert result.outcome == "reply"
    assert sum(p.score >= 0.01 for p in retriever.last) >= 2, "several clear the minimum"
    case = GoldenCase("c1", "en", "", "What happens on Saturday?", "faq", "auto_answer")
    record = groundedness_record(GroundednessCase(case, "passed", result), retriever.last, 0.01, {})
    used = [item["id"] for item in record["retrieved"] if item["used"]]  # type: ignore[attr-defined]
    assert used == [result.sources[0].id]


def test_a_billing_error_leaves_no_records_file(
    files: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    class Broke(FakeCompletion):
        def __call__(self, **kwargs: Any) -> dict[str, Any]:
            error = Exception('litellm.APIError: {"error": {"code": 402, "message": "x"}}')
            error.status_code = 402  # type: ignore[attr-defined]
            raise error

    path = tmp_path / "triage.jsonl"
    assert run([*base(files, "triage"), "--records", str(path)], Broke()) == 2
    assert not path.exists()
    assert list(tmp_path.glob(".*partial")) == []
    capsys.readouterr()


class TestUsageMeter:
    def test_counts_per_take_from_objects_and_dicts(self) -> None:
        responses = iter(
            [
                SimpleNamespace(usage=SimpleNamespace(prompt_tokens=10, completion_tokens=2)),
                {"usage": {"prompt_tokens": 5, "completion_tokens": 1}},
                {"choices": []},
            ]
        )
        ticks = iter([0.0, 1.5, 2.0])
        meter = UsageMeter(lambda **_: next(responses), clock=lambda: next(ticks))
        meter(model="m")
        meter(model="m")
        assert meter.take() == {
            "latency_ms": 1500,
            "calls": 2,
            "prompt_tokens": 15,
            "completion_tokens": 3,
        }
        meter(model="m")
        assert meter.take() == {
            "latency_ms": 500,
            "calls": 1,
            "prompt_tokens": 0,
            "completion_tokens": 0,
        }


class TestTheRunningCommit:
    def test_from_a_git_install_record(self, monkeypatch: pytest.MonkeyPatch) -> None:
        record = json.dumps({"url": "https://example.invalid", "vcs_info": {"commit_id": "abc123"}})
        dist = SimpleNamespace(read_text=lambda name: record if name == "direct_url.json" else None)
        monkeypatch.setattr("importlib.metadata.distribution", lambda _: dist)
        assert records.inbox_core_commit() == "abc123"

    def test_none_when_neither_install_record_nor_git_answers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def missing(_: str) -> Any:
            raise importlib.metadata.PackageNotFoundError("inbox-core")

        def no_git(*_: Any, **__: Any) -> Any:
            raise OSError("no git")

        monkeypatch.setattr("importlib.metadata.distribution", missing)
        monkeypatch.setattr("importlib.metadata.version", missing)
        monkeypatch.setattr("subprocess.run", no_git)
        assert records.inbox_core_commit() is None
        header = records.run_header("triage", {"model": "m"})
        assert header["inbox_core_version"] is None
        assert header["inbox_core_commit"] is None
        assert header["model"] == "m"
