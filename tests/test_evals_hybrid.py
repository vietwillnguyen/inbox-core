"""The groundedness eval's top-3 hit rate, hybrid mode and hand-off gate.

Intent: INC-277's approved plan, part build-hybrid-search - a top-3 hit rate over labelled
answering entries, and the groundedness and hand-off gates runnable in keyword and hybrid modes.
"""

from __future__ import annotations

import io
import json
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from inbox_core.evals.cli import main
from inbox_core.knowledge import load_markdown_knowledge
from inbox_core.prompts import REFUSAL_SENTINEL
from tests.test_evals_cli import CONFIG_TOML, FakeCompletion

KNOWLEDGE = """# Example
## KB-01 Opening hours
Keywords: when, open
We open at 9am on Saturdays.

## KB-02 Secure bike parking
Customers may lock a bike in the courtyard cage overnight.
"""

CASUAL = "anywhere to stash my bike overnight"
GOLDEN = f"""
[[cases]]
id = "hours"
language = "en"
text = "When do you open on Saturday?"
expected_category = "faq"
expected_tier = "auto_answer"
must_mention = ["opens at 9am"]
entries = ["KB-01"]

[[cases]]
id = "casual"
language = "en"
text = "{CASUAL}"
expected_category = "faq"
expected_tier = "auto_answer"
must_mention = ["opens at 9am"]
entries = ["KB-02"]
"""


class Embedder:
    """Typed vectors: the casual question is about parking, the rest about hours."""

    def __init__(self, fail_after: int | None = None, about_parking: str = CASUAL) -> None:
        self.texts = 0
        self.fail_after = fail_after
        self.parking = ("Secure bike parking", about_parking)

    def __call__(self, **kwargs: Any) -> dict[str, Any]:
        inputs: Sequence[str] = kwargs["input"]
        self.texts += len(inputs)
        if self.fail_after is not None and self.texts > self.fail_after:
            raise TimeoutError("no answer")
        return {
            "data": [
                {"embedding": [0.0, 1.0] if text.split("\n")[0] in self.parking else [1.0, 0.0]}
                for text in inputs
            ]
        }


class Hands(FakeCompletion):
    """A generator that always finds the context insufficient."""

    def __call__(self, **kwargs: Any) -> dict[str, Any]:
        if kwargs["messages"][0]["content"].startswith("You are grading"):
            return super().__call__(**kwargs)
        return {"choices": [{"message": {"content": REFUSAL_SENTINEL}}]}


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


def run(
    files: dict[str, Path],
    *extra: str,
    fake: FakeCompletion | None = None,
    embedder: Embedder | None = None,
) -> tuple[int, str]:
    out = io.StringIO()
    code = main(
        [
            "groundedness",
            "--config",
            str(files["config"]),
            "--golden",
            str(files["golden"]),
            "--knowledge",
            str(files["knowledge"]),
            "--answerable-only",
            "--min-score",
            "0.1",
            *extra,
        ],
        completion=fake or FakeCompletion(),
        embedding=embedder,
        sleep=lambda _: None,
        stdout=out,
    )
    return code, out.getvalue()


def test_the_run_names_its_retrieval_and_counts_the_labelled_hits(
    files: dict[str, Path], tmp_path: Path
) -> None:
    out = tmp_path / "hybrid.json"

    _, printed = run(
        files, "--embedding-model", "fake/embed", "--out", str(out), embedder=Embedder()
    )

    summary = json.loads(out.read_text())
    assert (summary["retrieval"], summary["embedding_model"]) == ("hybrid", "fake/embed")
    assert (summary["top3_hits"], summary["top3_labelled"]) == (2, 2)
    assert "top-3 hit rate 100.0% (2 of 2 labelled cases" in printed


def test_a_casual_question_sharing_no_word_is_a_keyword_miss_and_a_hybrid_hit(
    files: dict[str, Path],
) -> None:
    casual = "anywhere to leave my ride"  # no word of it is in either entry
    files["golden"].write_text(GOLDEN.replace(CASUAL, casual), "utf-8")

    _, keyword = run(files)
    _, hybrid = run(
        files, "--embedding-model", "fake/embed", embedder=Embedder(about_parking=casual)
    )

    assert "top-3 hit rate 50.0% (1 of 2 labelled cases" in keyword
    assert "top-3 hit rate 100.0% (2 of 2 labelled cases" in hybrid


def test_a_wrong_label_is_a_miss(files: dict[str, Path]) -> None:
    files["golden"].write_text(GOLDEN.replace('"KB-02"', '"KB-99"'), "utf-8")

    _, printed = run(files, "--embedding-model", "fake/embed", embedder=Embedder())

    assert "top-3 hit rate 50.0% (1 of 2 labelled cases" in printed


def test_a_question_embedding_failure_fails_the_run_and_says_so(files: dict[str, Path]) -> None:
    code, printed = run(files, "--embedding-model", "fake/embed", embedder=Embedder(fail_after=2))

    assert code == 1
    assert "embedding fallbacks 2" in printed


def test_the_hand_off_gate_fails_a_run_whose_question_embeddings_fell_back(
    files: dict[str, Path],
) -> None:
    code, printed = run(
        files, "--max-answer-rate", "0", "--embedding-model", "fake/embed",
        fake=Hands(), embedder=Embedder(fail_after=2),
    )  # fmt: skip

    assert "hand-off gate: at most 0.0% answered, passed" in printed
    assert "embedding fallbacks" in printed
    assert code == 1


def test_the_hand_off_gate_passes_when_every_question_is_handed_to_a_person(
    files: dict[str, Path],
) -> None:
    code, printed = run(
        files, "--max-answer-rate", "0", "--embedding-model", "fake/embed",
        fake=Hands(), embedder=Embedder(),
    )  # fmt: skip

    assert code == 0, printed
    assert "hand-off gate: at most 0.0% answered, passed" in printed


def test_the_hand_off_gate_fails_when_a_question_is_answered(files: dict[str, Path]) -> None:
    code, printed = run(files, "--max-answer-rate", "0", "--embedding-model", "fake/embed",
                        embedder=Embedder())  # fmt: skip

    assert code == 1
    assert "hand-off gate: at most 0.0% answered, failed" in printed


def test_a_case_without_entries_is_not_counted(files: dict[str, Path]) -> None:
    unlabelled = """
[[cases]]
id = "unlabelled"
language = "en"
text = "Do you fix ebikes?"
expected_category = "faq"
expected_tier = "auto_answer"
must_mention = ["opens at 9am"]
"""
    files["golden"].write_text(GOLDEN + unlabelled, "utf-8")

    _, printed = run(files, "--embedding-model", "fake/embed", embedder=Embedder())

    assert "(2 of 2 labelled cases" in printed


@pytest.mark.parametrize(
    ("golden", "knowledge"),
    [
        ("deploy/demo/client/golden.toml", "deploy/demo/client/knowledge.md"),
        (
            "src/inbox_core/examples/tool_library/golden.toml",
            "src/inbox_core/examples/tool_library/knowledge.md",
        ),
    ],
)
def test_the_projects_golden_sets_label_entries_that_exist(golden: str, knowledge: str) -> None:
    root = Path(__file__).parent.parent
    ids = {e.id for e in load_markdown_knowledge(root / knowledge)}
    cases = tomllib.loads((root / golden).read_text(encoding="utf-8"))["cases"]

    answerable = [c for c in cases if c["expected_tier"] == "auto_answer" and c.get("must_mention")]
    assert answerable
    assert all(c.get("entries") for c in answerable)
    assert all(set(c["entries"]) <= ids for c in answerable)
