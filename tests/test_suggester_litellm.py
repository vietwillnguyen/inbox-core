"""The model call behind suggestions: one tagged request, a typed answer, errors without text.

Intent: INC-134's plan - one billed call with spend purpose ``suggestion`` that reads the handed-off
message and the person's words, and returns a title, keywords and an answer, or ``one-off``;
for an edited draft it also says whether a fact was added or corrected.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from inbox_core.adapters.litellm import PURPOSES, LiteLLMSuggester, gateway_tags
from inbox_core.suggestions import SuggestionRequest, SuggestionUnavailable
from tests.test_classifiers import FakeCompletion

QUESTION = "Do you rent out cargo bikes for a weekend?"
REPLY = "Yes, we rent cargo bikes for a weekend at 40 dollars a day."
ORIGINAL = "Thanks for asking, a person will answer soon."


def request(**changes: Any) -> SuggestionRequest:
    values: dict[str, Any] = {
        "trigger": "handoff_gap",
        "question": QUESTION,
        "replies": (REPLY,),
        "original": None,
        "languages": {"en": "English", "es": "Spanish"},
        "organisation": "Example Bike Workshop",
        "channel_kind": "web_widget",
        "inbox": "3",
    }
    values.update(changes)
    return SuggestionRequest(**values)


def answer(**changes: Any) -> str:
    payload: dict[str, Any] = {
        "one_off": False,
        "title": "Do you rent out cargo bikes?",
        "keywords": ["cargo", "rent"],
        "answer": "Yes, cargo bikes rent for 40 dollars a day.",
        "language": "en",
        "fact": "none",
    }
    payload.update(changes)
    return json.dumps(payload)


def test_suggestion_is_a_spend_purpose_the_gateway_tags() -> None:
    assert "suggestion" in PURPOSES
    assert gateway_tags(client="c", purpose="suggestion")[-1] == "purpose:suggestion"


def test_one_call_carries_the_handed_off_message_and_the_persons_words() -> None:
    fake = FakeCompletion(content=answer())
    draft = LiteLLMSuggester(
        model="litellm_proxy/assistant", completion=fake, client_id="example-bike-workshop"
    ).suggest(request())
    assert len(fake.calls) == 1
    call = fake.calls[0]
    given = json.loads(call["messages"][1]["content"])
    assert (given["question"], given["replies"]) == (QUESTION, [REPLY])
    assert "original" not in given
    assert call["extra_body"]["metadata"]["tags"] == [
        "client:example-bike-workshop",
        "channel:web_widget",
        "inbox:3",
        "purpose:suggestion",
    ]
    assert (draft.title, draft.keywords, draft.language, draft.fact) == (
        "Do you rent out cargo bikes?",
        ("cargo", "rent"),
        "en",
        "none",
    )


def test_an_edited_draft_is_given_with_its_original_and_the_fact_is_read_back() -> None:
    fake = FakeCompletion(content=answer(fact="added"))
    draft = LiteLLMSuggester(completion=fake).suggest(
        request(trigger="edited_fact", original=ORIGINAL)
    )
    assert json.loads(fake.calls[0]["messages"][1]["content"])["original"] == ORIGINAL
    assert draft.fact == "added"


def test_the_schema_limits_the_language_to_the_clients_own_and_other() -> None:
    fake = FakeCompletion(content=answer())
    LiteLLMSuggester(completion=fake).suggest(request())
    schema = fake.calls[0]["response_format"]["json_schema"]["schema"]
    assert schema["properties"]["language"]["enum"] == ["en", "es", "other"]


def test_a_one_off_case_comes_back_as_one_off() -> None:
    draft = LiteLLMSuggester(completion=FakeCompletion(content=answer(one_off=True))).suggest(
        request()
    )
    assert draft.one_off


def test_a_language_outside_the_list_comes_back_empty() -> None:
    draft = LiteLLMSuggester(completion=FakeCompletion(content=answer(language="other"))).suggest(
        request()
    )
    assert draft.language == ""


@pytest.mark.parametrize(
    "content",
    ["not json", "[]", json.dumps({"title": "x"}), answer(fact="maybe"), answer(keywords="cargo")],
)
def test_a_malformed_answer_is_unavailable_and_quotes_nothing(content: str) -> None:
    with pytest.raises(SuggestionUnavailable) as raised:
        LiteLLMSuggester(completion=FakeCompletion(content=content)).suggest(request())
    assert content not in str(raised.value) or content == "not json"
    assert REPLY not in str(raised.value)


def test_a_provider_error_that_echoes_the_prompt_is_redacted() -> None:
    fake = FakeCompletion(error=RuntimeError(f"bad request for {REPLY} and {QUESTION}"))
    with pytest.raises(SuggestionUnavailable) as raised:
        LiteLLMSuggester(completion=fake).suggest(request())
    assert REPLY not in str(raised.value)
    assert QUESTION not in str(raised.value)
