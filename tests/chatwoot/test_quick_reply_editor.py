"""What the console's Quick replies editor needs from the service.

Intent (INC-171, the approved plan of INC-133): the Settings view lists the knowledge entries a
button may answer from with each entry's reply, read-only; "Try a message" shows the menu a
greeting or a button's words would get; a draft with quick replies publishes through the
settings version endpoints with their checks. Administrators only, as the rest of Settings.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from tests.chatwoot import test_quick_replies as quick_replies
from tests.chatwoot.conftest import Stack
from tests.chatwoot.fake import ADMIN_TOKEN, OTHER_AGENT_TOKEN
from tests.chatwoot.test_live_settings import SETTINGS, get, post, publish
from tests.chatwoot.test_quick_replies import quick_stack
from tests.chatwoot.test_tab import bearer, session_of


def draft_of(stack: Stack) -> dict[str, Any]:
    return copy.deepcopy(get(stack, SETTINGS).json()["settings"])


def tried(stack: Stack, text: str, draft: dict[str, Any] | None = None) -> dict[str, Any]:
    body = {"settings": draft or draft_of(stack), "text": text}
    response = post(stack, f"{SETTINGS}/try", body)
    assert response.status_code == 200, response.text
    return dict(response.json())


def step(trial: dict[str, Any], key: str) -> dict[str, Any]:
    return next(s for s in trial["steps"] if s["key"] == key)


def test_the_settings_view_lists_each_entry_with_its_replies_and_the_words_around_a_menu(
    tmp_path: Path,
) -> None:
    stack = quick_stack(tmp_path)
    view = get(stack, SETTINGS).json()
    entries = {e["id"]: e for e in view["quick_reply_entries"]}
    assert entries["TL-01"]["title"] == "Opening hours"
    assert entries["TL-01"]["current"] is True
    assert entries["TL-01"]["replies"] == {
        "en": "We are open Wednesdays 5pm to 8pm and Saturdays 10am to 2pm."
    }
    assert entries["TL-02"]["replies"] == {}
    assert view["quick_reply_texts"]["number_hint"]["en"] == "Reply with a number."
    assert view["quick_reply_texts"]["person"]["vi"] == "Gặp nhân viên"


def test_only_an_administrator_reads_the_entries(tmp_path: Path) -> None:
    stack = quick_stack(tmp_path)
    other = session_of(stack, OTHER_AGENT_TOKEN)
    assert stack.client.get(SETTINGS, headers=bearer(other)).status_code == 403
    assert "quick_reply_entries" in get(stack, SETTINGS, ADMIN_TOKEN).json()


def test_a_greeting_tried_shows_the_welcome_text_and_the_menu_and_sends_nothing(
    tmp_path: Path,
) -> None:
    stack = quick_stack(tmp_path)
    before = list(stack.chatwoot.writes)
    trial = tried(stack, "hello")
    assert trial["outcome"] == "would_send"
    assert trial["reply"] == "Welcome to the library."
    assert step(trial, "quick_reply")["result"].startswith("Matched in code as a greeting")
    assert [i["value"] for i in step(trial, "menu")["items"]] == [
        "Opening hours",
        "Where are you",
        "Talk to a person",
    ]
    assert list(stack.chatwoot.writes) == before


def test_a_buttons_words_tried_show_its_entry_reply_and_the_next_menu(tmp_path: Path) -> None:
    stack = quick_stack(tmp_path)
    draft = draft_of(stack)
    draft["quick_replies"]["buttons"][0]["next"] = ["where"]
    trial = tried(stack, "Opening hours", draft)
    assert trial["reply"] == "We are open Wednesdays 5pm to 8pm and Saturdays 10am to 2pm."
    assert step(trial, "quick_reply")["items"][0]["value"] == "TL-01 Opening hours"
    assert [i["value"] for i in step(trial, "menu")["items"]] == [
        "Where are you",
        "Talk to a person",
    ]


def test_a_button_whose_entry_has_no_reply_is_answered_by_the_model_from_that_entry(
    tmp_path: Path,
) -> None:
    stack = quick_stack(tmp_path)
    trial = tried(stack, "Where are you")
    assert trial["outcome"] == "would_send"
    assert trial["reply"] == ""
    why = step(trial, "delivery")["items"][0]["value"]
    assert "TL-02 has no reply in en" in why
    assert "answer from that entry alone" in why


def test_talk_to_a_person_tried_is_a_hand_off(tmp_path: Path) -> None:
    stack = quick_stack(tmp_path)
    trial = tried(stack, "Talk to a person")
    assert trial["outcome"] == "would_hand_off"
    assert "talk to a person" in step(trial, "delivery")["items"][0]["value"]


def test_a_sentence_that_only_mentions_hours_is_not_a_quick_reply(tmp_path: Path) -> None:
    stack = quick_stack(tmp_path)
    trial = tried(stack, "What are your opening hours?")
    assert all(s["key"] != "quick_reply" for s in trial["steps"])


def test_a_draft_with_quick_replies_publishes_and_a_missing_entry_does_not(
    tmp_path: Path,
) -> None:
    stack = quick_stack(tmp_path)
    draft = draft_of(stack)
    draft["quick_replies"]["welcome"]["en"] = "Hello and welcome."
    saved = publish(stack, draft, 1, "welcome words")
    assert saved.status_code == 200, saved.text
    assert get(stack, SETTINGS).json()["settings"]["quick_replies"]["welcome"]["en"] == (
        "Hello and welcome."
    )

    broken = draft_of(stack)
    broken["quick_replies"]["buttons"][0]["entry"] = "TL-99"
    refused = publish(stack, broken, 2)
    assert refused.status_code == 422
    names = {c["name"]: c for c in refused.json()["checks"]}
    assert names["quick_replies"]["status"] == "failed"
    assert get(stack, SETTINGS).json()["version"] == 2


def test_a_model_answer_from_the_entry_is_held_in_draft_mode_not_sent(tmp_path: Path) -> None:
    stack = quick_stack(tmp_path, mode="draft")
    trial = tried(stack, "Where are you")
    assert trial["outcome"] == "would_hold"
    assert trial["reply"] == ""
    assert "draft mode" in step(trial, "delivery")["items"][1]["value"].lower()


def test_a_fixed_reply_is_still_sent_in_draft_mode(tmp_path: Path) -> None:
    stack = quick_stack(tmp_path, mode="draft")
    assert tried(stack, "Opening hours")["outcome"] == "would_send"


def test_a_quick_reply_trial_carries_the_disclosure_line_a_sent_reply_would(
    tmp_path: Path,
) -> None:
    stack = quick_stack(tmp_path)
    draft = draft_of(stack)
    draft["delivery"]["disclosure"] = {"en": "You are talking to an assistant."}
    trial = tried(stack, "Opening hours", draft)
    assert trial["disclosure"] == "You are talking to an assistant."


def test_the_menu_a_trial_lists_is_the_one_the_channel_sends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    offering = quick_replies.QUICK.replace(
        'id = "hours"\nentry = "TL-01"', 'id = "hours"\nentry = "TL-01"\nnext = ["where"]'
    )
    monkeypatch.setattr(quick_replies, "QUICK", offering)
    pipeline = quick_stack(tmp_path).parts.pipeline
    web = pipeline.try_message("Opening hours", channel_kind="web_widget")
    assert web.menu == ("Where are you", "Talk to a person")
    email = pipeline.try_message("Opening hours", channel_kind="email")
    assert email.reply
    assert email.menu == ()
