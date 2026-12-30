"""The Test page's reads: the newest finished run, kept by the service, and a tried message.

Intent (INC-195, part test-page): the last run's count and time are kept by the service so they
survive a reload, only administrators read them, and a tried message reports the topic, the
language, who answers, the knowledge used and the signals, so Keep as a test can save it.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from inbox_core.evals.judge import Verdict
from tests.chatwoot.conftest import Stack, build_stack
from tests.chatwoot.fake import AGENT_TOKEN
from tests.chatwoot.test_live_settings import (
    HOURS,
    SETTINGS,
    WITH_GOLDEN,
    example,
    get,
    post,
    when_golden_runs_end,
)

TESTS = f"{SETTINGS}/tests"


@pytest.fixture
def live(tmp_path: Path) -> Iterator[Stack]:
    stack = build_stack(tmp_path, env=WITH_GOLDEN)
    yield stack
    stack.parts.store.close()


def judged(monkeypatch: pytest.MonkeyPatch) -> None:
    """A judge that accepts every answer, in place of a model."""
    from inbox_core.chatwoot import app

    monkeypatch.setattr(app, "judge_for", lambda *_args: lambda **kwargs: Verdict(True, {}, (), ""))


def test_before_any_run_there_is_no_last_run_and_only_administrators_read_it(
    live: Stack,
) -> None:
    body = get(live, TESTS).json()
    assert body["last_run"] is None
    assert isinstance(body["digest"], str)
    assert len(body["digest"]) == 64
    assert get(live, TESTS, AGENT_TOKEN).status_code == 403
    assert live.client.get(TESTS).status_code == 401


def test_a_finished_run_is_read_back_with_what_each_test_got(
    live: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    judged(monkeypatch)
    ended = when_golden_runs_end(monkeypatch)
    view = get(live, SETTINGS).json()
    mapping = example()
    mapping["smoke"] = {"questions": [{"question": HOURS, "answer_contains": ["Wednesdays"]}]}
    sent = post(
        live,
        f"{SETTINGS}/check",
        {"settings": mapping, "golden_cases": view["golden_cases"], "golden": True},
    )
    assert sent.status_code == 200, sent.text
    run = sent.json()["golden_run"]
    assert ended.wait(timeout=60)
    last = get(live, TESTS).json()
    assert last["last_run"]["id"] == run["id"]
    assert last["last_run"]["digest"] == sent.json()["digest"]
    check = last["last_run"]["check"]
    assert len(check["cases"]) == len(view["golden_cases"])
    assert all(
        set(row) <= {"id", "topic", "tier", "matched", "answer", "ok"} for row in check["cases"]
    )
    assert check["answer_checks"] == [{"number": 1, "status": "passed"}]
    # The reading is the stored one: the same again, with no message in it.
    assert get(live, TESTS).json() == last
    typed = " ".join(case["text"] for case in view["golden_cases"])
    assert not any(case["text"] in json.dumps(last) for case in view["golden_cases"])
    assert typed


def test_a_tried_message_names_its_topic_who_answers_and_the_knowledge_it_used(
    live: Stack,
) -> None:
    body: dict[str, Any] = post(live, "/tab/assistant/try", {"text": HOURS}).json()
    assert body["topic"] == "faq"
    assert body["tier"] == "auto_answer"
    assert body["language"] == "en"
    assert body["signals"] == []
    assert any(entry["used"] and entry["title"] for entry in body["knowledge"])
    assert body["mode"] in {"off", "draft", "auto"}


def test_a_message_dealt_with_before_the_model_is_asked_has_no_topic_to_keep(
    live: Stack,
) -> None:
    body = post(live, "/tab/assistant/try", {"text": "Are you a bot?"}).json()
    assert (body["topic"], body["language"]) == ("", "")
    assert body["tier"] == "auto_answer"
    assert "answered in code" in body["unsorted"]


def test_a_message_the_model_sorted_has_no_reason_for_being_unsorted(live: Stack) -> None:
    body = post(live, "/tab/assistant/try", {"text": "What are your opening hours?"}).json()
    assert body["unsorted"] == ""


def test_the_view_says_which_tests_came_from_the_file_and_when(
    live: Stack,
) -> None:
    """Intent (INC-195, tests-from-file): the Test page names the file import and its time."""
    view = get(live, SETTINGS).json()
    assert view["golden_file"]["version"] == 1
    assert view["golden_file"]["unchanged"] is True
    assert view["golden_file"]["at"] == view["at"]


def test_a_client_without_a_test_file_has_no_file_note(tmp_path: Path) -> None:
    stack = build_stack(tmp_path)
    try:
        assert get(stack, SETTINGS).json()["golden_file"] is None
    finally:
        stack.parts.store.close()


def test_the_view_says_the_tests_changed_after_the_console_publishes_other_ones(
    live: Stack,
) -> None:
    """Intent (INC-195, tests-from-file): once the console's tests differ, the page says so."""
    view = get(live, SETTINGS).json()
    body = {"settings": view["settings"], "golden_cases": view["golden_cases"][:-1], "base": 1}
    assert post(live, f"{SETTINGS}/publish", body).status_code == 200
    view = get(live, SETTINGS).json()
    assert view["version"] == 2
    assert view["golden_file"]["version"] == 1
    assert view["golden_file"]["unchanged"] is False
    assert post(live, f"{SETTINGS}/restore", {"version": 1, "base": 2}).status_code == 200
    assert get(live, SETTINGS).json()["golden_file"]["unchanged"] is True
