"""The on-demand eval command line, driven offline through an injected fake completion."""

from __future__ import annotations

import io
import json
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

from inbox_core.config import ConfigError
from inbox_core.evals.cli import main
from tests.test_evals import GOLDEN

CONFIG_TOML = """
[organisation]
name = "Example Bike Workshop"
summary = "a made-up bicycle repair workshop"

[triage]
confidence_threshold = 0.6
fallback_category = "other"

[triage.languages]
en = "English"
es = "Spanish"

[[triage.categories]]
name = "faq"
auto_answer = true
description = "a general question about the workshop"

[[triage.categories]]
name = "booking"
description = "the sender wants to book a repair"

[[triage.categories]]
name = "refund"
escalates_to = "needs_executive"
description = "the sender wants money back"

[[triage.categories]]
name = "other"
description = "anything else"

[[triage.categories]]
name = "automated"
escalates_to = "skip"
description = "not written by a person"
"""

KNOWLEDGE = """# Example
## KB-01 Opening hours
Keywords: abren, sabado
We open at 9am on Saturdays.
"""

PHRASE_KNOWLEDGE = KNOWLEDGE.replace(
    "Keywords: abren, sabado", "Keywords: when do you open on Saturday"
)
"""The faq-en case's question is exactly this entry's keyword: a phrase match."""


class FakeCompletion:
    """Answers like a perfect model: the expected signals, the entry text, a passing verdict."""

    def __init__(self, wrong: set[str] | None = None) -> None:
        self.cases = {case["text"]: case for case in tomllib.loads(GOLDEN)["cases"]}
        self.wrong = wrong or set()
        self.calls = 0

    def __call__(self, **kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        messages = kwargs["messages"]
        if "response_format" in kwargs:
            body = json.loads(messages[1]["content"])["body"]
            case = self.cases[body]
            category = "faq" if case["id"] in self.wrong else case["expected_category"]
            content = json.dumps(
                {
                    "category": category,
                    "language": case["language"],
                    "confidence": 0.95,
                    "asks_for_human": case.get("expected_asks_for_human", False),
                    "mentions_money_or_commitment": (
                        False
                        if case["id"] in self.wrong
                        else case.get("expected_mentions_money", False)
                    ),
                }
            )
        elif messages[0]["content"].startswith("You are grading"):
            prompt = messages[0]["content"]
            block = prompt.split("REQUIRED FACTS:\n", 1)[1].split("\n\n", 1)[0]
            facts = [line[2:] for line in block.splitlines() if line.startswith("- ")]
            content = json.dumps(
                {"mentions": dict.fromkeys(facts, True), "grounded": True, "violations": []}
            )
        else:
            content = "We open at 9am on Saturdays."
        return {"choices": [{"message": {"content": content}}]}


@pytest.fixture
def files(tmp_path: Path) -> dict[str, Path]:
    paths = {
        "config": tmp_path / "client.toml",
        "golden": tmp_path / "golden.toml",
        "knowledge": tmp_path / "knowledge.md",
    }
    paths["config"].write_text(CONFIG_TOML, encoding="utf-8")
    paths["golden"].write_text(GOLDEN, encoding="utf-8")
    paths["knowledge"].write_text(KNOWLEDGE, encoding="utf-8")
    return paths


def run(argv: list[str], fake: FakeCompletion) -> tuple[int, str]:
    out = io.StringIO()
    code = main(argv, completion=fake, sleep=lambda _: None, stdout=out)
    return code, out.getvalue()


def base(files: dict[str, Path], command: str) -> list[str]:
    return [command, "--config", str(files["config"]), "--golden", str(files["golden"])]


def test_triage_passes_the_gate_and_writes_numbers_only(
    files: dict[str, Path], tmp_path: Path
) -> None:
    out_path = tmp_path / "evidence" / "triage.json"
    code, printed = run([*base(files, "triage"), "--out", str(out_path)], FakeCompletion())
    assert code == 0
    assert "executive recall  100.0%" in printed
    summary = json.loads(out_path.read_text(encoding="utf-8"))
    assert summary["executive_gate_passed"] is True
    assert summary["golden_set"] == "golden.toml"
    dumped = out_path.read_text(encoding="utf-8")
    for case in tomllib.loads(GOLDEN)["cases"]:
        assert case["text"] not in dumped


def test_triage_exits_non_zero_on_a_missed_escalation(files: dict[str, Path]) -> None:
    code, printed = run(base(files, "triage"), FakeCompletion(wrong={"refund-en"}))
    assert code == 1
    assert "executive recall  50.0%" in printed


def test_groundedness_and_calibration(files: dict[str, Path], tmp_path: Path) -> None:
    answers = tmp_path / "answers.json"
    grounded = tmp_path / "grounded.json"
    code, printed = run(
        [
            *base(files, "groundedness"),
            "--knowledge",
            str(files["knowledge"]),
            "--min-score",
            "0.1",
            "--out",
            str(grounded),
            "--answers-out",
            str(answers),
        ],
        FakeCompletion(),
    )
    assert code == 0, printed
    assert "correctness 100.0%" in printed
    assert json.loads(grounded.read_text(encoding="utf-8"))["grounded"] == 2
    assert len(json.loads(answers.read_text(encoding="utf-8"))["answers"]) == 2

    sweep = tmp_path / "sweep.json"
    code, printed = run(
        [*base(files, "calibrate"), "--answers", str(answers), "--out", str(sweep)],
        FakeCompletion(),
    )
    assert code == 0
    assert "executive recall" in printed
    assert "min score" in printed
    payload = json.loads(sweep.read_text(encoding="utf-8"))
    assert payload["errors"] == 0
    assert len(payload["answer_sweep"]) > 0


def test_every_gateway_call_of_a_groundedness_run_names_the_client(
    files: dict[str, Path],
) -> None:
    tags: list[list[str]] = []

    class Recording(FakeCompletion):
        def __call__(self, **kwargs: Any) -> dict[str, Any]:
            tags.append(kwargs["extra_body"]["metadata"]["tags"])
            return super().__call__(**kwargs)

    gateway = "litellm_proxy/assistant"
    code, printed = run(
        [
            *base(files, "groundedness"),
            "--knowledge",
            str(files["knowledge"]),
            "--min-score",
            "0.1",
            "--model",
            gateway,
            "--judge-model",
            gateway,
        ],
        Recording(),
    )
    assert code == 0, printed
    purposes = {tag for call in tags for tag in call if tag.startswith("purpose:")}
    assert purposes == {"purpose:answer", "purpose:judge"}
    assert all("client:example-bike-workshop" in call for call in tags)


def test_a_phrase_match_is_answered_whatever_the_minimum_score(
    files: dict[str, Path], tmp_path: Path
) -> None:
    files["knowledge"].write_text(PHRASE_KNOWLEDGE, encoding="utf-8")
    answers = tmp_path / "answers.json"
    code, printed = run(
        [
            *base(files, "groundedness"),
            "--knowledge",
            str(files["knowledge"]),
            "--min-score",
            "99",
            "--answers-out",
            str(answers),
        ],
        FakeCompletion(),
    )
    # faq-es is no phrase match, so the minimum score refuses it: 50% fails the gate.
    assert code == 1
    assert "judged 1, grounded 1, refused 1" in printed
    assert "answer rate 50.0% (1 of 2 answerable cases answered; a hand-off is a miss)" in printed
    [answer] = json.loads(answers.read_text(encoding="utf-8"))["answers"]
    assert answer["id"] == "faq-en"
    assert answer["similarity"] < 99
    assert answer["phrase_match"] is True

    sweep = tmp_path / "sweep.json"
    run(
        [*base(files, "calibrate"), "--answers", str(answers), "--out", str(sweep)],
        FakeCompletion(),
    )
    rows = json.loads(sweep.read_text(encoding="utf-8"))["answer_sweep"]
    assert {row["answered"] for row in rows} == {1}


class TestAnswerRate:
    """``--min-answer-rate`` fails a run that hands off too many answerable cases."""

    def grounded(self, files: dict[str, Path], tmp_path: Path, *extra: str) -> tuple[int, str]:
        out = tmp_path / "grounded.json"
        code, printed = run(
            [
                *base(files, "groundedness"),
                "--knowledge",
                str(files["knowledge"]),
                "--out",
                str(out),
                *extra,
            ],
            FakeCompletion(),
        )
        self.summary = json.loads(out.read_text(encoding="utf-8"))
        return code, printed

    def test_reported_in_the_summary(self, files: dict[str, Path], tmp_path: Path) -> None:
        code, _ = self.grounded(files, tmp_path, "--min-score", "0.1")
        assert code == 0
        assert self.summary["answer_rate"] == 1.0
        assert self.summary["refused_case_ids"] == []
        assert self.summary["min_answer_rate"] is None

    def test_below_the_minimum_fails_the_run(self, files: dict[str, Path], tmp_path: Path) -> None:
        # Correctness counts the refusals too; the answer-rate gate names them as such.
        code, printed = self.grounded(
            files, tmp_path, "--min-score", "99", "--min-answer-rate", "0.5"
        )
        assert code == 1
        assert "answer rate 0.0% (0 of 2 answerable cases answered" in printed
        assert "(the gate: 50.0%)" in printed
        assert self.summary["refused_case_ids"] == ["faq-en", "faq-es"]
        assert self.summary["answer_rate_gate_passed"] is False

    def test_an_answerable_only_set(self, files: dict[str, Path], tmp_path: Path) -> None:
        text = files["golden"].read_text(encoding="utf-8")
        files["golden"].write_text(text[: text.index('[[cases]]\nid = "refund-en"')])
        code, printed = self.grounded(
            files, tmp_path, "--min-score", "0.1", "--answerable-only", "--min-answer-rate", "1"
        )
        assert code == 0, printed
        assert self.summary["answerable_cases"] == 2
        assert self.summary["answer_rate_gate_passed"] is True

    @pytest.mark.parametrize("value", ["-0.1", "1.5", "nan"])
    def test_the_minimum_is_a_share(
        self, files: dict[str, Path], tmp_path: Path, value: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit):
            self.grounded(files, tmp_path, "--min-answer-rate", value)
        assert "between 0 and 1" in capsys.readouterr().err


def test_calibrate_reads_answers_written_before_phrase_matches(
    files: dict[str, Path], tmp_path: Path
) -> None:
    answers = tmp_path / "answers.json"
    answers.write_text(
        json.dumps({"answers": [{"id": "faq-en", "similarity": 0.2, "passed": True}]}),
        encoding="utf-8",
    )
    sweep = tmp_path / "sweep.json"
    run(
        [*base(files, "calibrate"), "--answers", str(answers), "--out", str(sweep)],
        FakeCompletion(),
    )
    rows = json.loads(sweep.read_text(encoding="utf-8"))["answer_sweep"]
    assert rows[-1]["answered"] == 0


def test_calibrate_without_answers(files: dict[str, Path]) -> None:
    code, printed = run(base(files, "calibrate"), FakeCompletion())
    assert code == 0
    assert "min score" not in printed


def test_without_litellm_the_command_explains_the_extra(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setitem(sys.modules, "litellm", None)
    assert main(base(files, "triage")) == 2
    assert "inbox-core[litellm]" in capsys.readouterr().err


class BlockedKeyError(Exception):
    """Shaped like LiteLLM's error for a key Google refuses."""

    status_code = 403


class RejectingCompletion(FakeCompletion):
    """A perfect model, except that classifying a ``rejected`` case (or any) is refused."""

    def __init__(self, rejected: set[str] | None = None) -> None:
        super().__init__()
        self.rejected = rejected

    def __call__(self, **kwargs: Any) -> dict[str, Any]:
        if "response_format" in kwargs:
            body = json.loads(kwargs["messages"][1]["content"])["body"]
            if self.rejected is None or self.cases[body]["id"] in self.rejected:
                self.calls += 1
                payload = {
                    "error": {
                        "code": 403,
                        "message": "Requests to this API are blocked. key=AIzaSyFAKEFAKEFAKEFAKE",
                        "status": "PERMISSION_DENIED",
                        "details": [{"reason": "API_KEY_SERVICE_BLOCKED"}],
                    }
                }
                raise BlockedKeyError(f"litellm.PermissionDeniedError: {json.dumps(payload)}")
        return super().__call__(**kwargs)


CASES = len(tomllib.loads(GOLDEN)["cases"])


def test_triage_with_every_case_refused_shows_why_and_no_score(
    files: dict[str, Path], tmp_path: Path
) -> None:
    out_path = tmp_path / "triage.json"
    code, printed = run([*base(files, "triage"), "--out", str(out_path)], RejectingCompletion())
    assert code == 1
    assert "100.0%" not in printed.replace("(the gate: 100.0%)", "")
    assert "category accuracy n/a" in printed
    assert "language accuracy n/a" in printed
    assert "executive recall  n/a" in printed
    assert f"errors            {CASES}" in printed
    assert f"answered 0 of {CASES} cases" in printed
    assert f"{CASES} cases: " in printed
    assert "API_KEY_SERVICE_BLOCKED" in printed
    assert "Requests to this API are blocked." in printed
    assert "AIzaSy" not in printed
    dumped = out_path.read_text(encoding="utf-8")
    summary = json.loads(dumped)
    assert summary["errors"] == CASES
    assert summary["answered"] == 0
    assert summary["category_accuracy"] is None
    assert len(summary["error_messages"]) == CASES
    assert all("API_KEY_SERVICE_BLOCKED" in line for line in summary["error_messages"])
    assert "AIzaSy" not in dumped
    for case in tomllib.loads(GOLDEN)["cases"]:
        assert case["text"] not in dumped


def test_triage_with_some_cases_refused_says_what_the_score_covers(
    files: dict[str, Path],
) -> None:
    code, printed = run(base(files, "triage"), RejectingCompletion(rejected={"faq-en"}))
    assert code == 1
    assert f"accuracies cover only the {CASES - 1} of {CASES} cases that were answered" in printed
    assert "faq-en: " in printed
    assert "API_KEY_SERVICE_BLOCKED" in printed


def test_a_clean_triage_run_prints_no_error_lines(files: dict[str, Path]) -> None:
    code, printed = run(base(files, "triage"), FakeCompletion())
    assert code == 0
    assert "errors            0" in printed
    assert "cover only" not in printed


def test_calibrate_with_every_case_refused_shows_why_and_no_score(
    files: dict[str, Path], tmp_path: Path
) -> None:
    sweep = tmp_path / "sweep.json"
    code, printed = run([*base(files, "calibrate"), "--out", str(sweep)], RejectingCompletion())
    assert code == 1
    assert "100.0%" not in printed
    assert "n/a" in printed
    assert f"answered 0 of {CASES} cases" in printed
    assert "API_KEY_SERVICE_BLOCKED" in printed
    payload = json.loads(sweep.read_text(encoding="utf-8"))
    assert payload["errors"] == CASES
    assert len(payload["error_messages"]) == CASES
    assert payload["triage_sweep"][0]["executive_recall"] is None


def test_groundedness_prints_why_cases_did_not_pass(files: dict[str, Path]) -> None:
    code, printed = run(
        [*base(files, "groundedness"), "--knowledge", str(files["knowledge"]), "--min-score", "99"],
        FakeCompletion(),
    )
    assert code == 1
    assert "correctness 0.0%" in printed
    assert "2 cases: no knowledge entry scored at least 99.00" in printed


class TestTheMinimumRetrievalScore:
    """``--min-score``, else the client's ``knowledge.min_score``, else 1.0 as before."""

    def grounded(
        self, files: dict[str, Path], tmp_path: Path, *extra: str, config: str = ""
    ) -> tuple[str, dict[str, Any]]:
        if config:
            files["config"].write_text(CONFIG_TOML + config, encoding="utf-8")
        out = tmp_path / "grounded.json"
        _, printed = run(
            [
                *base(files, "groundedness"),
                "--knowledge",
                str(files["knowledge"]),
                "--out",
                str(out),
                *extra,
            ],
            FakeCompletion(),
        )
        return printed, json.loads(out.read_text(encoding="utf-8"))

    def test_unset_everywhere_it_is_one(self, files: dict[str, Path], tmp_path: Path) -> None:
        printed, summary = self.grounded(files, tmp_path)
        assert summary["min_score"] == 1.0
        assert "min score 1.00 (the default)" in printed

    def test_the_client_setting_is_used(self, files: dict[str, Path], tmp_path: Path) -> None:
        printed, summary = self.grounded(files, tmp_path, config="[knowledge]\nmin_score = 99\n")
        assert summary["min_score"] == 99.0
        assert "min score 99.00 (knowledge.min_score)" in printed
        assert "2 cases: no knowledge entry scored at least 99.00" in printed

    def test_the_flag_wins_over_the_client_setting(
        self, files: dict[str, Path], tmp_path: Path
    ) -> None:
        printed, summary = self.grounded(
            files, tmp_path, "--min-score", "0.1", config="[knowledge]\nmin_score = 99\n"
        )
        assert summary["min_score"] == 0.1
        assert "min score 0.10 (--min-score)" in printed
        assert "correctness 100.0%" in printed


class CitingCompletion(FakeCompletion):
    """A perfect model that, when asked to, cites the entry it answered from."""

    def __call__(self, **kwargs: Any) -> dict[str, Any]:
        response = super().__call__(**kwargs)
        system = kwargs["messages"][0]["content"]
        if "response_format" not in kwargs and "SOURCES: [first-id]" in system:
            message = response["choices"][0]["message"]
            message["content"] += "\nSOURCES: [KB-01]"
        return response


class TestWholeKnowledge:
    """``knowledge.answering = "whole"``: every entry is the context, whatever the score."""

    WHOLE = '[knowledge]\nanswering = "whole"\nmin_score = 99\n'

    def test_every_case_is_answered_from_the_entries_it_cites(
        self, files: dict[str, Path], tmp_path: Path
    ) -> None:
        files["config"].write_text(CONFIG_TOML + self.WHOLE, encoding="utf-8")
        out, records = tmp_path / "grounded.json", tmp_path / "records.jsonl"
        code, printed = run(
            [
                *base(files, "groundedness"),
                "--knowledge",
                str(files["knowledge"]),
                "--out",
                str(out),
                "--records",
                str(records),
            ],
            CitingCompletion(),
        )
        assert code == 0, printed
        assert "answering from the whole knowledge (about 13 tokens" in printed
        assert "min score" not in printed
        assert "answer rate 100.0%" in printed
        assert json.loads(out.read_text(encoding="utf-8"))["answering"] == "whole"
        lines = [json.loads(line) for line in records.read_text(encoding="utf-8").splitlines()]
        assert lines[0]["answering"] == "whole"
        assert [line["cited"] for line in lines[1:]] == [["KB-01"], ["KB-01"]]
        assert all("SOURCES" not in line["answer"] for line in lines[1:])

    def test_knowledge_over_the_limit_is_refused(self, files: dict[str, Path]) -> None:
        files["config"].write_text(
            CONFIG_TOML + self.WHOLE + "whole_max_tokens = 5\n", encoding="utf-8"
        )
        with pytest.raises(ConfigError, match=r"over knowledge\.whole_max_tokens \(5\)"):
            run(
                [*base(files, "groundedness"), "--knowledge", str(files["knowledge"])],
                CitingCompletion(),
            )


class QuotaError(Exception):
    status_code = 429

    def __init__(self) -> None:
        body = {
            "error": {"code": 429, "message": "Quota exceeded.", "status": "RESOURCE_EXHAUSTED"}
        }
        super().__init__(f"litellm.RateLimitError: {json.dumps(body)}")


class RateLimitedJudgeCompletion(FakeCompletion):
    """A perfect model whose judge is always over its quota."""

    def __call__(self, **kwargs: Any) -> dict[str, Any]:
        if kwargs["messages"][0]["content"].startswith("You are grading"):
            self.calls += 1
            raise QuotaError()
        return super().__call__(**kwargs)


def test_groundedness_reports_a_rate_limited_judge_as_errors(
    files: dict[str, Path], tmp_path: Path
) -> None:
    slept: list[float] = []
    out = io.StringIO()
    grounded = tmp_path / "grounded.json"
    fake = RateLimitedJudgeCompletion()
    code = main(
        [
            *base(files, "groundedness"),
            "--knowledge",
            str(files["knowledge"]),
            "--min-score",
            "0.1",
            "--out",
            str(grounded),
        ],
        completion=fake,
        sleep=slept.append,
        stdout=out,
    )
    printed = out.getvalue()
    assert code == 1
    assert "correctness n/a" in printed
    assert "correctness 0.0%" not in printed
    assert "2 cases: judge rate limited, gave up after" in printed
    assert "Quota exceeded." in printed
    assert slept, "the judge's 429s were retried with backoff"
    summary = json.loads(grounded.read_text(encoding="utf-8"))
    assert summary["errors"] == 2
    assert summary["correctness"] is None
    assert all("rate limited" in line for line in summary["error_messages"])


def test_triage_retries_a_rate_limit_then_scores_normally(files: dict[str, Path]) -> None:
    class OnceLimited(FakeCompletion):
        def __call__(self, **kwargs: Any) -> dict[str, Any]:
            if self.calls == 0:
                self.calls += 1
                raise QuotaError()
            return super().__call__(**kwargs)

    slept: list[float] = []
    out = io.StringIO()
    code = main(base(files, "triage"), completion=OnceLimited(), sleep=slept.append, stdout=out)
    assert code == 0, out.getvalue()
    assert "errors            0" in out.getvalue()
    assert len(slept) == 1


def test_a_402_out_of_credits_stops_the_run_at_once(
    files: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Regression: Gemini's 402 RESOURCE_EXHAUSTED was retried as a 429 for about 20 minutes."""

    class CreditsError(Exception):
        status_code = 402

        def __init__(self) -> None:
            body = {
                "error": {
                    "code": 402,
                    "message": "Your prepayment credits are depleted.",
                    "status": "RESOURCE_EXHAUSTED",
                }
            }
            super().__init__(f"litellm.APIError: GeminiException - {json.dumps(body)}")

    class Broke(FakeCompletion):
        def __call__(self, **kwargs: Any) -> dict[str, Any]:
            self.calls += 1
            raise CreditsError()

    slept: list[float] = []
    fake = Broke()
    out_path = tmp_path / "triage.json"
    code = main(
        [*base(files, "triage"), "--out", str(out_path)],
        completion=fake,
        sleep=slept.append,
        stdout=io.StringIO(),
    )
    assert code == 2
    assert fake.calls == 1, "neither the rate-limit retry nor the triage retry tried again"
    assert slept == []
    assert not out_path.exists(), "no score is written for a run that did not happen"
    err = capsys.readouterr().err
    assert "out of credits" in err
    assert "prepayment credits are depleted" in err


def test_an_error_echoing_an_email_about_money_is_one_case_error(
    files: dict[str, Path], tmp_path: Path
) -> None:
    class EchoError(Exception):
        status_code = 400

    class EchoesOneCase(FakeCompletion):
        def __call__(self, **kwargs: Any) -> dict[str, Any]:
            if "response_format" in kwargs:
                body = json.loads(kwargs["messages"][1]["content"])["body"]
                if self.cases[body]["id"] == "faq-en":
                    self.calls += 1
                    raise EchoError(
                        "litellm.BadRequestError: could not parse request: My card showed"
                        " insufficient funds, can I pay the prepayment in cash?"
                    )
            return super().__call__(**kwargs)

    out_path = tmp_path / "triage.json"
    code, printed = run([*base(files, "triage"), "--out", str(out_path)], EchoesOneCase())
    assert code == 1
    assert "errors            1" in printed
    assert "out of credits" not in printed
    assert json.loads(out_path.read_text(encoding="utf-8"))["errors"] == 1


PREFERENCES = {"provider": {"data_collection": "deny", "zdr": True}}
"""OpenRouter's provider preferences, as the demo sends them (EVAL_RESULTS follow-up 5)."""


@pytest.mark.parametrize("command", ["triage", "groundedness"])
def test_extra_body_reaches_every_model_call(files: dict[str, Path], command: str) -> None:
    sent: list[dict[str, Any]] = []

    class Recording(FakeCompletion):
        def __call__(self, **kwargs: Any) -> dict[str, Any]:
            sent.append(kwargs.get("extra_body", {}))
            return super().__call__(**kwargs)

    argv = [*base(files, command), "--extra-body", json.dumps(PREFERENCES)]
    if command == "groundedness":
        argv += ["--knowledge", str(files["knowledge"]), "--min-score", "0.1"]
    code, printed = run(argv, Recording())
    assert code == 0, printed
    assert len(sent) > 3
    assert all(body["provider"] == PREFERENCES["provider"] for body in sent)


def test_extra_body_keeps_the_gateway_tags(files: dict[str, Path]) -> None:
    sent: list[dict[str, Any]] = []

    class Recording(FakeCompletion):
        def __call__(self, **kwargs: Any) -> dict[str, Any]:
            sent.append(kwargs["extra_body"])
            return super().__call__(**kwargs)

    argv = [
        *base(files, "triage"),
        "--model",
        "litellm_proxy/assistant",
        "--extra-body",
        json.dumps(PREFERENCES),
    ]
    code, printed = run(argv, Recording())
    assert code == 0, printed
    assert all(body["provider"] == PREFERENCES["provider"] for body in sent)
    assert all("purpose:triage" in body["metadata"]["tags"] for body in sent)


def test_without_extra_body_a_direct_call_sends_none(files: dict[str, Path]) -> None:
    sent: list[dict[str, Any]] = []

    class Recording(FakeCompletion):
        def __call__(self, **kwargs: Any) -> dict[str, Any]:
            sent.append(kwargs)
            return super().__call__(**kwargs)

    code, printed = run(base(files, "triage"), Recording())
    assert code == 0, printed
    assert all("extra_body" not in call for call in sent)


@pytest.mark.parametrize("text", ["not json", "[1, 2]", '"zdr"'])
def test_a_bad_extra_body_is_refused_before_any_call(
    files: dict[str, Path], text: str, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeCompletion()
    with pytest.raises(SystemExit) as stopped:
        run([*base(files, "triage"), "--extra-body", text], fake)
    assert stopped.value.code == 2
    assert fake.calls == 0
    assert "--extra-body" in capsys.readouterr().err
