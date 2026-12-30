"""Suggested answers as a setting an administrator turns on and off, saved in a version.

Intent: the captain could not turn suggested answers on, because the switch lived in each
client's deploy file. It is now a setting in a settings version, taking effect at publish like
History reading. Turning it on first needs a tick that the published privacy wording says the
team's reply reaches the AI model provider, and the version records who ticked and when. The
reader key follows History reading: where the server holds one nothing is typed, where it holds
none the publish takes the typed key into the secret store and is refused without it. Turning
off stops new suggestions and keeps approved answers. A client file that already sets the switch
is the starting value.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine

from inbox_core.chatwoot.app import settings_candidates
from inbox_core.config import ClientConfig
from inbox_core.settings_versions import SqlAlchemySettingsVersions
from inbox_core.store.sqlalchemy import create_schema
from tests.chatwoot.conftest import Stack, build_stack, message_payload, resolved_payload
from tests.chatwoot.fake import ADMIN_TOKEN, AGENT_TOKEN
from tests.chatwoot.test_chatwoot_side import (  # noqa: F401 - fixtures used by name
    account,
    broker_socket,
    example,
    steps_for,
    versions,
)
from tests.chatwoot.test_live_settings import SETTINGS, get, post, publish
from tests.chatwoot.test_tab import bearer, session_of
from tests.suggestions.support import REPLY, FakeSuggester

ASKED = "Are penguins welcome at the aquarium?"
KEY_TYPED = "agent-token-0123456789abcdef"


def on(mapping: dict[str, Any], **extra: Any) -> dict[str, Any]:
    mapping["suggestions"] = {"enabled": True, **extra}
    return mapping


def turn_on(stack: Stack, *, confirmed: bool, secrets: dict[str, str] | None = None) -> Any:
    body: dict[str, Any] = {
        "settings": on(example()),
        "base": versions(stack),
        "suggestions_confirmed": confirmed,
    }
    if secrets:
        body["secrets"] = secrets
    return post(stack, f"{SETTINGS}/publish", body)


def a_team_reply_and_resolution(stack: Stack, conversation: int) -> None:
    """A visitor asks, a person answers, the conversation resolves."""
    base = conversation * 100
    stack.chatwoot.conversation(conversation, contact_name="Visitor Example")
    stack.visitor_says(conversation, base, ASKED)
    stack.chatwoot.message(base + 1, conversation, REPLY, message_type=1, sender_type="User")
    stack.webhook(
        message_payload(conversation, base + 1, REPLY, message_type="outgoing", sender_type="user")
    )
    stack.chatwoot.conversations[conversation]["status"] = "resolved"
    assert stack.webhook(resolved_payload(conversation)).status_code == 200


@pytest.fixture
def held(tmp_path: Path, request: pytest.FixtureRequest) -> Any:
    """A service that holds a reader key from its environment and starts with suggestions off."""
    suggester = FakeSuggester()
    stack = build_stack(
        tmp_path,
        history_token=AGENT_TOKEN,
        suggester=suggester,
        suggestions=False,
        host_steps=steps_for(request.getfixturevalue("broker_socket")),
    )
    yield stack, suggester
    stack.parts.store.close()


@pytest.fixture
def keyless(tmp_path: Path, request: pytest.FixtureRequest) -> Any:
    """A service that holds no reader key."""
    suggester = FakeSuggester()
    stack = build_stack(
        tmp_path,
        suggester=suggester,
        suggestions=False,
        host_steps=steps_for(request.getfixturevalue("broker_socket")),
    )
    yield stack, suggester
    stack.parts.store.close()


def test_turning_on_without_the_tick_is_refused_and_changes_nothing(held: Any) -> None:
    stack, suggester = held
    base = versions(stack)
    refused = turn_on(stack, confirmed=False)
    assert refused.status_code == 422
    assert "privacy wording" in json.dumps(refused.json())
    assert versions(stack) == base
    a_team_reply_and_resolution(stack, 20)
    assert (suggester.calls, stack.parts.store.list()) == (0, ())


def test_the_tick_turns_it_on_at_publish_and_the_version_records_who_and_when(held: Any) -> None:
    stack, suggester = held
    saved = turn_on(stack, confirmed=True)
    assert saved.status_code == 200, saved.text
    number = versions(stack)
    recorded = get(stack, f"{SETTINGS}/versions/{number}").json()["settings"]["suggestions"]
    # The administrator of the fake Chatwoot is user 1; the time is the service's own.
    assert recorded["enabled"] is True
    assert recorded["confirmed_by"] == "chatwoot-user:1"
    assert recorded["confirmed_at"].startswith("20")
    assert {"suggestions.enabled", "suggestions.confirmed_by", "suggestions.confirmed_at"} <= set(
        saved.json()["changed"]
    )
    a_team_reply_and_resolution(stack, 20)
    assert suggester.calls == 1
    listed = stack.client.get(
        "/tab/assistant/suggestions?status=waiting", headers=bearer(session_of(stack, ADMIN_TOKEN))
    ).json()
    assert listed["written"] is True
    assert len(listed["suggestions"]) == 1


def test_a_confirmation_written_into_the_draft_is_replaced_by_the_signed_in_person(
    held: Any,
) -> None:
    stack, _ = held
    forged = on(example(), confirmed_by="someone-else", confirmed_at="2020-01-01T00:00:00")
    refused = post(
        stack,
        f"{SETTINGS}/publish",
        {"settings": forged, "base": versions(stack), "suggestions_confirmed": False},
    )
    assert refused.status_code == 422
    accepted = post(
        stack,
        f"{SETTINGS}/publish",
        {"settings": forged, "base": versions(stack), "suggestions_confirmed": True},
    )
    assert accepted.status_code == 200
    stamped = get(stack, SETTINGS).json()["settings"]["suggestions"]
    assert stamped["confirmed_by"] == "chatwoot-user:1"
    assert stamped["confirmed_at"] != "2020-01-01T00:00:00"


def test_staying_on_keeps_the_original_confirmation(held: Any) -> None:
    stack, _ = held
    assert turn_on(stack, confirmed=True).status_code == 200
    first = get(stack, SETTINGS).json()["settings"]["suggestions"]
    again = on(example(), confirmed_by="x", confirmed_at="y")
    assert publish(stack, again, versions(stack)).status_code == 200
    assert get(stack, SETTINGS).json()["settings"]["suggestions"] == first


def test_a_server_that_holds_the_reader_key_needs_nothing_typed(held: Any) -> None:
    stack, _ = held
    assert get(stack, f"{SETTINGS}/chatwoot").json()["reader_key"] is True
    assert turn_on(stack, confirmed=True).status_code == 200


def test_a_server_without_the_key_refuses_until_it_is_typed_then_stores_it(
    keyless: Any, tmp_path: Path
) -> None:
    stack, suggester = keyless
    assert get(stack, f"{SETTINGS}/chatwoot").json()["reader_key"] is False
    base = versions(stack)
    refused = turn_on(stack, confirmed=True)
    assert refused.status_code == 422
    assert "reader key" in json.dumps(refused.json())
    assert versions(stack) == base
    accepted = turn_on(stack, confirmed=True, secrets={"CHATWOOT_HISTORY_TOKEN": KEY_TYPED})
    assert accepted.status_code == 200, accepted.text
    assert json.loads((tmp_path / "state" / "step-secrets.json").read_text()) == {
        "CHATWOOT_HISTORY_TOKEN": KEY_TYPED
    }
    assert KEY_TYPED not in get(stack, SETTINGS).text
    assert get(stack, f"{SETTINGS}/chatwoot").json()["reader_key"] is True
    a_team_reply_and_resolution(stack, 20)
    assert suggester.calls == 1


def test_turning_off_stops_new_suggestions_and_keeps_approved_answers(held: Any) -> None:
    stack, suggester = held
    assert turn_on(stack, confirmed=True).status_code == 200
    a_team_reply_and_resolution(stack, 20)
    approve = post(stack, "/tab/assistant/suggestions/1/approve", {})
    assert approve.status_code == 200, approve.text
    off = example()
    off["suggestions"] = {"enabled": False}
    assert publish(stack, off, versions(stack)).status_code == 200
    stored = get(stack, SETTINGS).json()["settings"]["suggestions"]
    assert stored == {"enabled": False}
    before = suggester.calls
    a_team_reply_and_resolution(stack, 21)
    assert suggester.calls == before
    assert [s for s in stack.parts.store.list() if s.conversation_id == 21] == []
    answers = get(stack, "/tab/assistant/answers").json()
    assert len(answers["answers"]) == 1
    listed = get(stack, "/tab/assistant/suggestions?status=waiting").json()
    assert listed["written"] is False


def test_a_restore_never_turns_it_on(held: Any) -> None:
    stack, _ = held
    assert turn_on(stack, confirmed=True).status_code == 200
    on_version = versions(stack)
    off = example()
    off["suggestions"] = {"enabled": False}
    assert publish(stack, off, on_version).status_code == 200
    restored = post(
        stack,
        f"{SETTINGS}/restore",
        {"version": on_version, "base": versions(stack)},
    )
    assert restored.status_code == 422
    assert get(stack, SETTINGS).json()["settings"]["suggestions"] == {"enabled": False}


def test_a_client_file_that_sets_the_switch_is_the_starting_value(tmp_path: Path) -> None:
    suggester = FakeSuggester()
    stack = build_stack(tmp_path, history_token=AGENT_TOKEN, suggester=suggester, suggestions=True)
    try:
        assert get(stack, SETTINGS).json()["settings"]["suggestions"] == {"enabled": True}
        a_team_reply_and_resolution(stack, 20)
        assert suggester.calls == 1
        # The file's own choice carries no console confirmation, and staying on needs none.
        assert (
            publish(stack, get(stack, SETTINGS).json()["settings"], versions(stack)).status_code
            == 200
        )
    finally:
        stack.parts.store.close()


def test_a_client_file_without_the_section_starts_off(tmp_path: Path) -> None:
    suggester = FakeSuggester()
    stack = build_stack(tmp_path, history_token=AGENT_TOKEN, suggester=suggester, suggestions=False)
    try:
        a_team_reply_and_resolution(stack, 20)
        assert suggester.calls == 0
        listed = get(stack, "/tab/assistant/suggestions?status=waiting").json()
        assert listed["written"] is False
    finally:
        stack.parts.store.close()


def test_a_golden_pass_for_a_draft_as_checked_holds_for_it_as_saved() -> None:
    """The stamps are set at publish; they must not make a checked draft a different draft."""
    from inbox_core.chatwoot.live import draft_digest

    checked = on(example())
    saved = on(example(), confirmed_by="chatwoot-user:1", confirmed_at="2026-12-29T16:58:00-08:00")
    assert draft_digest(checked, []) == draft_digest(saved, [])
    assert draft_digest(checked, []) != draft_digest(example(), [])


def test_a_failed_newer_off_version_never_falls_back_to_an_older_on_version() -> None:
    """Start-up passes over an on version that sits behind a newer off version."""
    engine = create_engine("sqlite://")
    create_schema(engine)
    saved = SqlAlchemySettingsVersions(engine)
    base = saved.save(
        on(example(), confirmed_by="a", confirmed_at="b"),
        base=0,
        author="Dana",
        note="",
        source="console",
    )
    off = example()
    saved.save(off, base=base.number, author="Dana", note="", source="console")
    skipped: list[int] = []
    file_config = ClientConfig.from_mapping(example(), "file")

    order = [number for _, number in settings_candidates(saved, file_config, skipped)]

    assert order == [2, 0]
    assert skipped == [1]
    engine.dispose()
