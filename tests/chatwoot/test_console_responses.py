"""The console's Responses and Identity views, and Try a message.

Intent (the captain, on the console's Responses part): a read-only Responses
view of the client's category table grouped by who answers, the money rules,
tone, fixed replies and the AI disclosure line; Try a message as a dry run with
no send, no store and no audit record; and an Identity view whose name and icon
changes land as a request for a reviewed configuration change.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from inbox_core.examples.demo import EXAMPLE_DIR
from inbox_core.notify import RecordingTransport
from tests.chatwoot.conftest import PUBLIC_ORIGIN, Stack, build_stack
from tests.chatwoot.fake import AGENT_TOKEN
from tests.chatwoot.test_console import admin, get
from tests.chatwoot.test_tab import session_of

EXTRA = """

[agent]
name = "Mai"
icon = "heart"

[delivery.disclosure]
en = "Hi, I'm {agent}, the Brambleford assistant, an AI."

[voice]
tone = "warm and brief"
emoji = "none"

[triage]
prices = "published_prices_only"
published_money_topics = ["how to give money from inside the library"]
"""


def stack_with(tmp_path: Path, extra: str = "", *, mode: str = "draft", **env: str) -> Stack:
    text = (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
    # The example already has [triage]; fold our keys into it.
    extra = extra.replace(
        '\n[triage]\nprices = "published_prices_only"\npublished_money_topics = '
        '["how to give money from inside the library"]\n',
        "",
    )
    text = text.replace(
        "[triage]\n",
        '[triage]\nprices = "published_prices_only"\n'
        'published_money_topics = ["how to give money from inside the library"]\n',
        1,
    )
    config = tmp_path / "client.toml"
    config.write_text(text + extra)
    return build_stack(
        tmp_path,
        mode=mode,
        env={
            "INBOX_CORE_CONFIG": str(config),
            "INBOX_CORE_IDENTITY_REQUESTS": str(tmp_path / "identity.jsonl"),
            **env,
        },
    )


def post(
    stack: Stack, path: str, session: str, body: dict[str, Any], origin: str = PUBLIC_ORIGIN
) -> Any:
    return stack.client.post(
        path, json=body, headers={"Authorization": f"Bearer {session}", "Origin": origin}
    )


def trial(stack: Stack, text: str, **body: Any) -> Any:
    return post(stack, "/tab/assistant/try", admin(stack), {"text": text, **body})


def test_responses_groups_every_category_by_who_answers(tmp_path: Path) -> None:
    stack = stack_with(tmp_path, EXTRA)
    body = get(stack, "/tab/assistant/responses", admin(stack)).json()
    groups = {g["who"]: [c["name"] for c in g["categories"]] for g in body["groups"]}
    assert groups == {
        "assistant": ["faq", "membership"],
        "coordinators": ["reservation", "other"],
        "senior_person": ["damage_report", "donation", "press", "complaint"],
        "nobody": ["automated"],
    }
    faq = body["groups"][0]["categories"][0]
    assert faq["description"].startswith("a general question about the library")


def test_responses_shows_money_tone_fixed_replies_and_the_disclosure_with_the_name(
    tmp_path: Path,
) -> None:
    stack = stack_with(tmp_path, EXTRA)
    body = get(stack, "/tab/assistant/responses", admin(stack)).json()
    assert body["money"]["prices"] == "published_prices_only"
    assert body["money"]["topics"] == ["how to give money from inside the library"]
    assert body["voice"]["styles"] == [
        {
            "language": "",
            "tone": "warm and brief",
            "formality": "",
            "warmth": "",
            "emoji": "none",
            "sign_off": "",
            "set": True,
        }
    ]
    kinds = {(r["kind"], r["language"]): r for r in body["fixed_replies"]}
    assert kinds[("holding", "en")]["text"].startswith("Thanks for writing to the Brambleford")
    assert kinds[("identity", "en")]["built_in"] is True
    assert "Brambleford Tool Library" in kinds[("identity", "en")]["text"]
    assert ("template", "en") in kinds
    assert body["disclosure"]["lines"] == [
        {"language": "en", "text": "Hi, I'm Mai, the Brambleford assistant, an AI."}
    ]


def test_a_client_with_no_tone_or_disclosure_says_so(stack: Stack) -> None:
    body = get(stack, "/tab/assistant/responses", admin(stack)).json()
    assert body["voice"] == {"enabled": False, "styles": []}
    assert body["disclosure"]["on"] is False


def test_a_client_with_no_category_the_assistant_answers_still_has_a_responses_view(
    tmp_path: Path,
) -> None:
    stack = stack_with(tmp_path, EXTRA)
    path = tmp_path / "client.toml"
    text = path.read_text().replace("auto_answer = true", "auto_answer = false")
    path.write_text(re.sub(r"(?m)^confidence_threshold = .*\n", "", text))
    stack = build_stack(tmp_path, mode="draft", env={"INBOX_CORE_CONFIG": str(path)})
    response = get(stack, "/tab/assistant/responses", admin(stack))
    assert response.status_code == 200
    body = response.json()
    assert body["confidence_threshold"] is None
    assert next(g for g in body["groups"] if g["who"] == "assistant")["categories"] == []
    assert trial(stack, "What are your opening hours?").status_code == 200


def test_try_refuses_a_message_over_the_length_limit(stack: Stack) -> None:
    assert trial(stack, "a" * 2000).status_code == 200
    assert trial(stack, "a" * 2001).status_code in (400, 422)


def test_an_ordinary_agent_is_refused_responses_try_and_identity(tmp_path: Path) -> None:
    stack = stack_with(tmp_path, EXTRA)
    agent = session_of(stack, AGENT_TOKEN)
    for path in ("/tab/assistant/responses", "/tab/assistant/identity"):
        assert get(stack, path, agent).status_code == 403
    assert post(stack, "/tab/assistant/try", agent, {"text": "hi"}).status_code == 403
    assert (
        post(stack, "/tab/assistant/identity/requests", agent, {"name": "Rae"}).status_code == 403
    )
    assert stack.client.get("/tab/assistant/responses").status_code == 401
    assert not (tmp_path / "identity.jsonl").exists()


def test_try_a_message_answers_from_knowledge_and_sends_stores_and_audits_nothing(
    tmp_path: Path,
) -> None:
    stack = stack_with(tmp_path, EXTRA)
    response = trial(stack, "What are your opening hours?")
    assert response.status_code == 200
    body = response.json()
    assert body["outcome"] == "would_hold"  # the example runs in draft mode
    assert body["mode"] == "draft"
    assert body["disclosure"] == ""  # a held reply goes without the line
    keys = [step["key"] for step in body["steps"]]
    assert keys == ["guard", "triage", "tier", "history", "knowledge", "checks", "delivery"]
    knowledge = next(s for s in body["steps"] if s["key"] == "knowledge")
    assert any(item["used"] for item in knowledge["items"])
    assert body["reply"]
    assert stack.audit.records == []
    assert stack.chatwoot.writes == []
    # The trial took no conversation id and no stored message: the first real one is number 1.
    stack.visitor_says(31, 901, "What are your opening hours?")
    assert [r.conversation_id for r in stack.audit.records] == [1]


def test_a_reply_that_would_be_sent_opens_with_the_disclosure_line_and_the_agents_name(
    tmp_path: Path,
) -> None:
    stack = stack_with(tmp_path, EXTRA, mode="auto")
    body = trial(stack, "What are your opening hours?").json()
    assert body["outcome"] == "would_send"
    assert body["disclosure"] == "Hi, I'm Mai, the Brambleford assistant, an AI."


def test_try_a_message_that_mentions_money_goes_to_a_person_with_no_reply(tmp_path: Path) -> None:
    stack = stack_with(tmp_path, EXTRA)
    body = trial(stack, "I want to donate 50 pounds, how do I pay?").json()
    assert body["outcome"] == "would_hand_off"
    assert body["reply"] == ""
    assert body["steps"][-1]["key"] == "delivery"
    assert stack.audit.records == []


@pytest.mark.parametrize("text", ["", "   "])
def test_try_refuses_an_empty_message(stack: Stack, text: str) -> None:
    assert trial(stack, text).status_code in (400, 422)


def test_try_refuses_another_origin_and_a_foreign_inbox(stack: Stack) -> None:
    session = admin(stack)
    path = "/tab/assistant/try"
    assert (
        post(stack, path, session, {"text": "hi"}, origin="https://evil.example").status_code == 403
    )
    assert post(stack, path, session, {"text": "hi", "inbox_id": 99}).status_code == 400


def test_try_is_limited_to_a_few_a_minute_because_each_calls_the_model(stack: Stack) -> None:
    session = admin(stack)
    codes = [
        post(
            stack, "/tab/assistant/try", session, {"text": "What are your opening hours?"}
        ).status_code
        for _ in range(12)
    ]
    assert codes[:10] == [200] * 10
    assert codes[10:] == [429, 429]


def test_try_under_an_inbox_uses_that_inboxes_mode(tmp_path: Path) -> None:
    stack = stack_with(tmp_path, EXTRA, INBOX_CORE_MODE_INBOXES="1=auto")
    body = trial(stack, "What are your opening hours?", inbox_id=1).json()
    assert body["mode"] == "auto"
    assert body["outcome"] == "would_send"


def test_identity_shows_name_icon_and_what_chatwoot_is_called(tmp_path: Path) -> None:
    stack = stack_with(tmp_path, EXTRA)
    body = get(stack, "/tab/assistant/identity", admin(stack)).json()
    assert (body["name"], body["icon"], body["in_chatwoot_as"]) == ("Mai", "heart", "Mai")
    assert body["icons"] == ["heart", "star", "leaf", "sun"]
    assert body["disclosure_example"] == "Hi, I'm Mai, the Brambleford assistant, an AI."


def test_identity_without_a_name_falls_back_to_the_organisation_assistant(tmp_path: Path) -> None:
    stack = stack_with(tmp_path)
    body = get(stack, "/tab/assistant/identity", admin(stack)).json()
    assert body["name"] is None
    assert body["in_chatwoot_as"] == "Brambleford Tool Library assistant"


def test_a_name_and_icon_change_is_recorded_not_applied_and_the_operator_is_told(
    tmp_path: Path,
) -> None:
    stack = stack_with(tmp_path, EXTRA, INBOX_CORE_ALERT_URL="json://alerts.example")
    service = stack.parts.service
    assert service._operator_alerts is not None
    service._operator_alerts._transport = RecordingTransport()
    response = post(
        stack, "/tab/assistant/identity/requests", admin(stack), {"name": "Rae", "icon": "star"}
    )
    assert response.status_code == 200
    assert response.json()["name"] == "Rae"
    lines = (tmp_path / "identity.jsonl").read_text().splitlines()
    assert [json.loads(line)["state"] for line in lines] == ["pending"]
    shown = get(stack, "/tab/assistant/identity", admin(stack)).json()
    assert (shown["name"], shown["icon"]) == ("Mai", "heart")
    assert [(r["name"], r["icon"]) for r in shown["requests"]] == [("Rae", "star")]
    sent = service._operator_alerts._transport.sent
    assert len(sent) == 1
    assert "Rae" not in sent[0][0] + sent[0][1]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"name": "Mai", "icon": "heart"},
        {"name": "  "},
        {"name": "x" * 41},
        {"name": "Mai {agent}"},
        {"icon": "skull"},
    ],
)
def test_a_change_that_is_empty_unchanged_or_invalid_is_refused(
    tmp_path: Path, body: dict[str, Any]
) -> None:
    stack = stack_with(tmp_path, EXTRA)
    response = post(stack, "/tab/assistant/identity/requests", admin(stack), body)
    assert response.status_code == 400
    assert not (tmp_path / "identity.jsonl").exists()


def test_the_same_change_twice_is_refused_and_another_origin_too(tmp_path: Path) -> None:
    stack = stack_with(tmp_path, EXTRA)
    session = admin(stack)
    path = "/tab/assistant/identity/requests"
    assert post(stack, path, session, {"icon": "sun"}).status_code == 200
    assert post(stack, path, session, {"icon": "sun"}).status_code == 409
    assert (
        post(stack, path, session, {"icon": "leaf"}, origin="https://evil.example").status_code
        == 403
    )


def test_a_service_with_no_request_list_says_so(stack: Stack) -> None:
    assert get(stack, "/tab/assistant/identity", admin(stack)).json()["can_request"] is False
    response = post(stack, "/tab/assistant/identity/requests", admin(stack), {"name": "Rae"})
    assert response.status_code == 503
