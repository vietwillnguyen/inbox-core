"""``view``: eval records and live audit records as trace trees in one static page.

Made-up records only.
"""

from __future__ import annotations

import io
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from inbox_core.evals import cli
from inbox_core.evals.cli import main
from inbox_core.evals.trace import Run, load_run, pair_triage, render_page
from tests.test_evals_cli import base, files
from tests.test_evals_records import Metered

__all__ = ["files"]  # the fixture, imported so pytest finds it here

COMMIT = "0123456789abcdef0123456789abcdef01234567"


def header(command: str, **extra: Any) -> dict[str, Any]:
    return {
        "type": "run",
        "records_version": 1,
        "command": command,
        "started_at": "2026-01-02T10:00:00+00:00",
        "inbox_core_version": "0.1.0",
        "inbox_core_commit": COMMIT,
        "golden_set": "golden.toml",
        "model": "provider/model-a",
        **extra,
    }


def triage_case(
    case_id: str, text: str, *, got: str = "faq", tier: str = "auto_answer"
) -> dict[str, Any]:
    expected = {"category": "faq", "tier": "auto_answer", "language": "en", "mentions_money": False}
    predicted = {
        "category": got,
        "tier": tier,
        "language": "en",
        "confidence": 0.9,
        "mentions_money": False,
    }
    return {
        "type": "case",
        "id": case_id,
        "language": "en",
        "subject": "",
        "text": text,
        "note": "",
        "expected": expected,
        "predicted": predicted,
        "correct": {"category": got == "faq", "tier": tier == "auto_answer", "language": True},
        "missed_executive": False,
        "error": None,
        "latency_ms": 1200,
        "calls": 1,
        "prompt_tokens": 100,
        "completion_tokens": 10,
    }


def grounded_case(case_id: str, text: str, outcome: str = "passed", **extra: Any) -> dict[str, Any]:
    answered = outcome in ("passed", "failed")
    record = {
        "type": "case",
        "id": case_id,
        "language": "en",
        "subject": "",
        "text": text,
        "note": "",
        "expected": {
            "category": "faq",
            "tier": "auto_answer",
            "must_mention": ["nine"],
            "must_not_answer": [],
        },
        "outcome": outcome,
        "reason": "" if outcome == "passed" else "missing nine",
        "answer": "We open at nine." if answered else None,
        "handler_reason": "" if answered else "no knowledge entry scored at least 5.00",
        "min_score": 5.0,
        "retrieved": [
            {
                "id": "KB-01",
                "title": "Opening hours",
                "url": "https://bikes.example/hours",
                "score": 7.5 if answered else 1.2,
                "used": answered,
            },
            {"id": "KB-02", "title": "Location", "url": None, "score": 0.8, "used": False},
        ],
        "judge": (
            {
                "passes": outcome == "passed",
                "grounded": True,
                "mentioned": {"nine": outcome == "passed"},
                "violations": [],
                "reasoning": "The reply gives the opening time from the context.",
            }
            if answered
            else None
        ),
        "latency_ms": 2000,
        "calls": 2,
        "prompt_tokens": 300,
        "completion_tokens": 20,
    }
    record.update(extra)
    return record


def write(path: Path, *items: object, raw: str = "") -> Path:
    lines = [json.dumps(item) for item in items]
    path.write_text("\n".join(lines) + "\n" + raw, encoding="utf-8")
    return path


def find(nodes: list[dict[str, Any]], label: str) -> dict[str, Any]:
    for node in nodes:
        if node["label"] == label:
            return node
    raise AssertionError(f"no {label!r} node in {[n['label'] for n in nodes]}")


def cases_by_key(run: Run) -> dict[str, dict[str, Any]]:
    return {case["key"]: case for case in run.cases}


class TestTriageRuns:
    def test_each_case_is_passed_failed_or_error_with_its_tree(self, tmp_path: Path) -> None:
        unclassified = triage_case("c3", "Hello?")
        unclassified.update(predicted=None, correct=None, error="rate limited")
        path = write(
            tmp_path / "triage.jsonl",
            header("triage", cases=3),
            triage_case("c1", "When do you open?"),
            triage_case("c2", "Refund me", got="refund", tier="needs_executive"),
            unclassified,
        )
        run = load_run(path, 0)
        assert run.kind == "triage"
        assert run.label == "triage"
        assert run.warnings == []
        cases = cases_by_key(run)
        assert {key: case["outcome"] for key, case in cases.items()} == {
            "c1": "passed",
            "c2": "failed",
            "c3": "error",
        }
        triage = find(cases["c2"]["tree"], "Triage")
        assert triage["value"] == "refund → needs_executive"
        category = find(triage["children"], "category")
        assert category["value"] == "refund (expected faq)"
        assert category["tone"] == "bad"
        assert find(cases["c3"]["tree"], "Error")["value"] == "rate limited"
        assert find(cases["c1"]["tree"], "Message")["block"] == "When do you open?"
        assert find(cases["c1"]["tree"], "Cost")["value"] == "1.2 s · 1 call(s) · 100 + 10 tokens"

    def test_a_missed_executive_case_is_flagged(self, tmp_path: Path) -> None:
        missed = triage_case("c1", "I want my money back")
        missed["missed_executive"] = True
        run = load_run(write(tmp_path / "t.jsonl", header("triage"), missed), 0)
        assert {"text": "missed executive", "tone": "bad"} in run.cases[0]["flags"]


class TestGroundednessRuns:
    def test_outcomes_map_to_passed_failed_and_handed_off(self, tmp_path: Path) -> None:
        path = write(
            tmp_path / "g.jsonl",
            header("groundedness", min_score=5.0, cases=4),
            grounded_case("g1", "When do you open?"),
            grounded_case("g2", "When do you open on Sunday?", "failed"),
            grounded_case("g3", "Do you sell pianos?", "refused"),
            grounded_case("g4", "Hello", "error", reason="generator rate limited"),
        )
        run = load_run(path, 0)
        assert [c["outcome"] for c in run.cases] == ["passed", "failed", "handed_off", "error"]
        assert ("min score", "5.0") in run.meta
        assert ("commit", COMMIT[:12]) in run.meta

    def test_the_tree_holds_retrieval_answer_and_verdict(self, tmp_path: Path) -> None:
        path = write(tmp_path / "g.jsonl", header("groundedness"), grounded_case("g1", "Open?"))
        tree = load_run(path, 0).cases[0]["tree"]
        retrieval = find(tree, "Retrieval")
        assert retrieval["value"] == "2 retrieved, 1 used (min score 5.00)"
        first, second = retrieval["children"]
        assert (first["label"], first["value"], first["meta"]) == ("7.50", "Opening hours", "KB-01")
        assert first["href"] == "https://bikes.example/hours"
        assert first["tone"] == "good"
        assert second["tone"] == "muted"
        assert "href" not in second
        assert find(tree, "Answer")["block"] == "We open at nine."
        judge = find(tree, "Judge")
        assert judge["value"] == "passes"
        assert find(judge["children"], "reasoning")["block"].startswith("The reply gives")

    def test_a_refusal_shows_why_and_that_the_judge_was_not_asked(self, tmp_path: Path) -> None:
        path = write(
            tmp_path / "g.jsonl", header("groundedness"), grounded_case("g1", "Pianos?", "refused")
        )
        tree = load_run(path, 0).cases[0]["tree"]
        assert find(tree, "Handed off")["value"] == "no knowledge entry scored at least 5.00"
        assert find(tree, "Judge")["value"] == "not asked: there was no answer"
        assert find(tree, "Retrieval")["value"] == "2 retrieved, 0 used (min score 5.00)"

    def test_post_checks_recorded_or_not(self, tmp_path: Path) -> None:
        path = write(
            tmp_path / "g.jsonl",
            header("groundedness"),
            grounded_case("old", "Open?"),
            grounded_case("ok", "Open?", checks=["payments:none", "prices:stated"]),
            grounded_case("bad", "Price?", checks=["payments:none", "prices:unstated"]),
            grounded_case("none", "Pianos?", "refused", checks=[]),
        )
        cases = cases_by_key(load_run(path, 0))
        assert find(cases["old"]["tree"], "Post-checks")["value"] == "not recorded"
        assert find(cases["ok"]["tree"], "Post-checks")["value"] == "pass"
        bad = find(cases["bad"]["tree"], "Post-checks")
        assert bad["value"] == "would hand off"
        assert find(bad["children"], "prices")["tone"] == "bad"
        assert {"text": "post-check would hand off", "tone": "bad"} in cases["bad"]["flags"]
        assert find(cases["none"]["tree"], "Post-checks")["value"].startswith("not run")


class TestTolerantReading:
    def test_a_newer_records_version_is_read_with_a_warning(self, tmp_path: Path) -> None:
        newer = grounded_case("g1", "Open?", future_field={"x": 1})
        path = write(tmp_path / "g.jsonl", header("groundedness", records_version=2), newer)
        run = load_run(path, 0)
        assert run.cases[0]["outcome"] == "passed"
        assert any("records_version 2" in warning for warning in run.warnings)

    def test_bad_lines_are_skipped_and_counted(self, tmp_path: Path) -> None:
        path = write(
            tmp_path / "g.jsonl",
            header("groundedness", cases=1),
            grounded_case("g1", "Open?"),
            raw='{"type": "case", "id": \n[1, 2]\n',
        )
        run = load_run(path, 0)
        assert len(run.cases) == 1
        assert "skipped 2 line(s) that were not JSON objects" in run.warnings

    def test_no_header_and_sparse_cases_still_render(self, tmp_path: Path) -> None:
        path = write(
            tmp_path / "g.jsonl",
            {"type": "case", "id": "g1", "retrieved": None, "judge": None},
            {"type": "case", "id": "g2", "retrieved": [{"score": "high"}], "expected": "faq"},
        )
        run = load_run(path, 0)
        assert run.kind == "groundedness"
        assert "no run header line: what ran is unknown" in run.warnings
        assert [c["outcome"] for c in run.cases] == ["error", "error"]
        assert find(run.cases[0]["tree"], "Retrieval")["value"] == "not recorded"
        assert find(run.cases[1]["tree"], "Retrieval")["children"][0]["label"] == "?"

    def test_a_header_that_miscounts_its_cases_is_reported(self, tmp_path: Path) -> None:
        path = write(tmp_path / "g.jsonl", header("groundedness", cases=3), grounded_case("g", "?"))
        assert "the header says 3 cases, the file holds 1" in load_run(path, 0).warnings

    def test_an_unrecognised_file_says_so(self, tmp_path: Path) -> None:
        run = load_run(write(tmp_path / "x.jsonl", {"hello": "world"}), 0)
        assert run.kind == "unknown"
        assert "neither eval records nor audit records were found" in run.warnings


def audit(message_id: str, **extra: Any) -> dict[str, Any]:
    record = {
        "at": "2026-01-02T10:00:00.123456",
        "channel": "web",
        "thread_key": "t1",
        "message_id": message_id,
        "conversation_id": 1,
        "category": "faq",
        "tier": "auto_answer",
        "confidence": 0.9,
        "classifier": "fake",
        "decision": "answered",
        "reason": "",
        "handler": "grounded_answer",
        "mode": "auto",
        "delivery": "sent",
        "held_because": "",
        "sources": ["KB-01"],
        "guard": "",
        "tags": [],
        "handoff_failures": [],
        "notifications": [],
        "retrieved": [{"id": "KB-01", "score": 7.25, "used": True}],
        "checks": ["payments:none", "prices:none"],
    }
    record.update(extra)
    return record


class TestLiveRuns:
    def test_jsonl_audit_records_become_messages_grouped_by_conversation(
        self, tmp_path: Path
    ) -> None:
        path = write(
            tmp_path / "audit.jsonl",
            audit("m2", at="2026-01-02T10:05:00", thread_key="t2", conversation_id=2),
            audit(
                "m1",
                decision="handed_off",
                reason="no knowledge entry scored at least 5.00",
                retrieved=[{"id": "KB-02", "score": 1.5, "used": False}],
                checks=[],
                sources=[],
                delivery="sent",
            ),
            audit("m3", decision="skipped", tier="skip", handler="", retrieved=[], checks=[]),
        )
        run = load_run(path, 0, titles={"KB-01": "Opening hours"})
        assert run.kind == "live"
        assert ("messages", "3") in run.meta
        assert ("conversations", "2") in run.meta
        assert [(c["key"], c["group"]) for c in run.cases] == [
            ("m1", "conversation 1 · web"),
            ("m3", "conversation 1 · web"),
            ("m2", "conversation 2 · web"),
        ]
        cases = cases_by_key(run)
        assert [cases[k]["outcome"] for k in ("m1", "m2", "m3")] == [
            "handed_off",
            "answered",
            "other",
        ]
        handed = cases["m1"]["tree"]
        assert find(handed, "Retrieval")["children"][0]["value"] == "KB-02"
        assert find(handed, "Post-checks")["value"].startswith("not run")
        assert find(handed, "Delivery")["value"] == "holding message sent"
        answered = cases["m2"]["tree"]
        entry = find(answered, "Retrieval")["children"][0]
        assert (entry["value"], entry["meta"]) == ("Opening hours", "KB-01")
        sources = find(find(answered, "Delivery")["children"], "sources")
        assert sources["value"] == "KB-01 (Opening hours)"
        assert find(cases["m3"]["tree"], "Retrieval")["value"] == "no handler ran"

    def test_a_handler_that_retrieves_nothing_is_not_shown_as_a_failed_retrieval(
        self, tmp_path: Path
    ) -> None:
        path = write(tmp_path / "audit.jsonl", audit("m1", handler="template", retrieved=[]))
        retrieval = find(load_run(path, 0).cases[0]["tree"], "Retrieval")
        assert (retrieval["value"], retrieval["tone"]) == ("nothing retrieved", "muted")

    def test_audit_lines_are_read_from_a_service_log(self, tmp_path: Path) -> None:
        log = tmp_path / "inbox-core.log"
        log.write_text(
            "INFO uvicorn running\n"
            f"INFO inbox_core.audit audit {json.dumps(audit('m1'))}\n"
            "WARNING inbox_core.pipeline message m1: something\n",
            encoding="utf-8",
        )
        run = load_run(log, 0)
        assert run.kind == "live"
        assert [case["key"] for case in run.cases] == ["m1"]
        assert run.warnings == []

    def test_records_from_before_retrieval_was_audited_still_render(self, tmp_path: Path) -> None:
        old = audit("m1")
        del old["retrieved"], old["checks"]
        run = load_run(write(tmp_path / "audit.jsonl", old), 0)
        tree = run.cases[0]["tree"]
        assert find(tree, "Retrieval")["value"] == "not recorded"
        assert find(tree, "Post-checks")["value"] == "not recorded"
        assert any("before retrieval was recorded" in w for w in run.warnings)

    def test_an_unstated_price_is_flagged(self, tmp_path: Path) -> None:
        record = audit(
            "m1",
            decision="handed_off",
            tier="needs_executive",
            checks=["payments:none", "prices:unstated"],
        )
        run = load_run(write(tmp_path / "audit.jsonl", record), 0)
        assert {"text": "post-check handed off", "tone": "bad"} in run.cases[0]["flags"]


class TestPairing:
    def runs(self, tmp_path: Path, triage_tier: str = "auto_answer") -> list[Run]:
        grounded = write(
            tmp_path / "grounded.jsonl",
            header("groundedness", started_at="2026-01-02T10:05:00+00:00"),
            grounded_case("g1", "When do you open?"),
            grounded_case("g2", "Where are you?"),
        )
        near = write(
            tmp_path / "triage-near.jsonl",
            header("triage", started_at="2026-01-02T10:04:00+00:00"),
            triage_case("g1", "When do you open?", tier=triage_tier),
            triage_case("g2", "A different message under the same id"),
        )
        far = write(
            tmp_path / "triage-far.jsonl",
            header("triage", started_at="2026-01-01T10:00:00+00:00"),
            triage_case("g1", "When do you open?"),
        )
        other = write(
            tmp_path / "triage-other-commit.jsonl",
            header("triage", inbox_core_commit="f" * 40, started_at="2026-01-02T10:05:00+00:00"),
            triage_case("g1", "When do you open?"),
        )
        runs = [load_run(path, n) for n, path in enumerate((grounded, near, far, other))]
        pair_triage(runs)
        return runs

    def test_the_closest_triage_run_of_the_same_commit_is_joined_by_id_and_text(
        self, tmp_path: Path
    ) -> None:
        grounded = self.runs(tmp_path)[0]
        assert grounded.paired_with == "triage-near"
        assert ("triage from", "triage-near (1 cases joined)") in grounded.meta
        cases = cases_by_key(grounded)
        assert cases["g1"]["tree"][1]["label"] == "Triage"
        assert cases["g1"]["tree"][1]["tone"] == "good"
        assert all(node["label"] != "Triage" for node in cases["g2"]["tree"])

    def test_a_case_triage_would_hand_off_is_flagged(self, tmp_path: Path) -> None:
        grounded = self.runs(tmp_path, triage_tier="needs_admin")[0]
        case = cases_by_key(grounded)["g1"]
        triage = case["tree"][1]
        assert triage["tone"] == "bad"
        assert {"text": "triage: needs_admin", "tone": "bad"} in case["flags"]
        assert any("never answered" in child.get("value", "") for child in triage["children"])

    def test_a_category_the_golden_set_does_not_expect_is_a_warning(self, tmp_path: Path) -> None:
        grounded = write(tmp_path / "g.jsonl", header("groundedness"), grounded_case("g1", "Open?"))
        triage = write(
            tmp_path / "t.jsonl", header("triage"), triage_case("g1", "Open?", got="booking")
        )
        runs = [load_run(grounded, 0), load_run(triage, 1)]
        pair_triage(runs)
        node = runs[0].cases[0]["tree"][1]
        assert node["tone"] == "warn"
        assert find(node["children"], "category")["value"] == (
            "booking, the golden set expects faq"
        )

    def test_nothing_is_joined_without_a_matching_triage_run(self, tmp_path: Path) -> None:
        grounded = write(tmp_path / "g.jsonl", header("groundedness"), grounded_case("g1", "?"))
        runs = [load_run(grounded, 0)]
        pair_triage(runs)
        assert runs[0].paired_with == ""


class TestThePage:
    def page(self, tmp_path: Path, text: str = "When do you open?") -> str:
        path = write(tmp_path / "g.jsonl", header("groundedness"), grounded_case("g1", text))
        return render_page([load_run(path, 0)], generated_at=datetime(2026, 1, 2, tzinfo=UTC))

    def data(self, page: str) -> dict[str, Any]:
        found = re.search(
            r'<script type="application/json" id="trace-data">(.*?)</script>', page, re.S
        )
        assert found is not None
        loaded: dict[str, Any] = json.loads(found.group(1))
        return loaded

    def test_the_page_is_self_contained(self, tmp_path: Path) -> None:
        page = self.page(tmp_path)
        assert page.startswith("<!DOCTYPE html>")
        assert "default-src 'none'" in page
        assert not re.search(r"<(link|img|iframe|object|embed)\b", page)
        assert not re.search(r"<script[^>]*\bsrc=", page)
        assert "@import" not in page
        assert not re.search(r"url\(", page)
        assert self.data(page)["runs"][0]["cases"][0]["key"] == "g1"

    def test_case_text_cannot_break_out_of_the_data_block(self, tmp_path: Path) -> None:
        hostile = "</script><script>alert(1)</script> & " + chr(0x2028)
        page = self.page(tmp_path, text=hostile)
        assert "</script><script>alert(1)" not in page
        data = self.data(page)
        assert data["runs"][0]["cases"][0]["tree"][0]["block"] == hostile
        assert data["generated_at"] == "2026-01-02T00:00:00+00:00"


class TestTheCommand:
    def test_view_writes_one_page_from_records_and_audit_without_a_model(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def no_model() -> None:
            raise AssertionError("view must not load a model client")

        monkeypatch.setattr(cli, "load_completion", no_model)
        records = write(tmp_path / "g.jsonl", header("groundedness"), grounded_case("g1", "?"))
        log = write(tmp_path / "audit.jsonl", audit("m1"))
        knowledge = tmp_path / "knowledge.md"
        knowledge.write_text("# Example\n## KB-01 Opening hours\nWe open at nine.\n", "utf-8")
        out = tmp_path / "pages" / "traces.html"
        printed = io.StringIO()
        code = main(
            [
                "view",
                str(records),
                str(log),
                "--out",
                str(out),
                "--knowledge",
                str(knowledge),
            ],
            stdout=printed,
        )
        assert code == 0
        page = out.read_text(encoding="utf-8")
        assert '"Opening hours"' in page
        assert "g: groundedness, 1 cases" in printed.getvalue()
        assert "audit: live, 1 messages" in printed.getvalue()
        assert f"wrote {out}" in printed.getvalue()

    def test_an_unreadable_knowledge_file_exits_2(self, tmp_path: Path) -> None:
        log = write(tmp_path / "audit.jsonl", audit("m1"))
        out = tmp_path / "traces.html"
        argv = ["view", str(log), "--out", str(out), "--knowledge", str(tmp_path / "missing.md")]
        assert main(argv, stdout=io.StringIO()) == 2
        assert not out.exists()

    def test_runs_with_the_same_file_name_are_told_apart_by_folder(self, tmp_path: Path) -> None:
        for day in ("2026-01-01", "2026-01-02"):
            (tmp_path / day).mkdir()
            write(tmp_path / day / "g.jsonl", header("groundedness"), grounded_case("g1", "?"))
        out = tmp_path / "traces.html"
        printed = io.StringIO()
        argv = [
            "view",
            str(tmp_path / "2026-01-01" / "g.jsonl"),
            str(tmp_path / "2026-01-02" / "g.jsonl"),
        ]
        assert main([*argv, "--out", str(out)], stdout=printed) == 0
        assert "2026-01-01/g: groundedness" in printed.getvalue()
        assert "2026-01-02/g: groundedness" in printed.getvalue()

    def test_files_with_the_same_stem_in_one_folder_are_told_apart(self, tmp_path: Path) -> None:
        # docs/demo.md's exported log beside an INBOX_CORE_AUDIT_PATH file of the same name.
        jsonl = write(tmp_path / "audit.jsonl", audit("m1"))
        log = tmp_path / "audit.log"
        log.write_text(
            "2026-01-02 10:00:00,000 inbox_core.audit INFO audit "
            + json.dumps(audit("m2"), sort_keys=True)
            + "\n",
            encoding="utf-8",
        )
        out = tmp_path / "traces.html"
        printed = io.StringIO()
        assert main(["view", str(log), str(jsonl), "--out", str(out)], stdout=printed) == 0
        labels = [line.split(":")[0] for line in printed.getvalue().splitlines()[:2]]
        assert len(set(labels)) == 2, labels

    def test_an_unreadable_input_exits_2(self, tmp_path: Path) -> None:
        code = main(["view", str(tmp_path / "missing.jsonl"), "--out", str(tmp_path / "x.html")])
        assert code == 2
        assert not (tmp_path / "x.html").exists()

    def test_records_written_by_the_runners_render_and_pair(
        self, files: dict[str, Path], tmp_path: Path
    ) -> None:
        triage, grounded = tmp_path / "triage.jsonl", tmp_path / "grounded.jsonl"
        for command, path, extra in (
            ("triage", triage, []),
            ("groundedness", grounded, ["--knowledge", str(files["knowledge"])]),
        ):
            argv = [*base(files, command), *extra, "--records", str(path), "--min-score", "0.1"]
            if command == "triage":
                argv = argv[:-2]
            main(argv, completion=Metered(), sleep=lambda _: None, stdout=io.StringIO())
        out = tmp_path / "traces.html"
        assert main(["view", str(triage), str(grounded), "--out", str(out)]) == 0
        page = out.read_text(encoding="utf-8")
        data = json.loads(
            re.search(r'id="trace-data">(.*?)</script>', page, re.S).group(1)  # type: ignore[union-attr]
        )
        kinds = {run["label"]: run for run in data["runs"]}
        assert kinds["triage"]["kind"] == "triage"
        assert kinds["grounded"]["paired_with"] == "triage"
        case = next(c for c in kinds["grounded"]["cases"] if c["key"] == "faq-en")
        labels = [node["label"] for node in case["tree"]]
        assert labels[:3] == ["Message", "Triage", "Expected"]
        assert "Post-checks" in labels
        checks = next(node for node in case["tree"] if node["label"] == "Post-checks")
        assert checks["value"] == "pass"
