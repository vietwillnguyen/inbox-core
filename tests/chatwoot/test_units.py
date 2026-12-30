"""Small parts of the connection: tokens, the sink, the wiring."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from inbox_core.chatwoot.app import DEFAULT_MIN_SCORE, build_service, default_handlers
from inbox_core.chatwoot.settings import SettingsError
from inbox_core.chatwoot.sink import ChatwootHandOff, ChatwootReplySink, conversation_id_of
from inbox_core.chatwoot.tab_auth import AttemptLimiter, TabAuthError, TabSigner, same_origin
from inbox_core.config import KnowledgePolicy
from inbox_core.handlers import ExtractiveGenerator, HandlerRequest
from inbox_core.handoff import HandOffRequest
from inbox_core.knowledge import InMemoryRetriever, KnowledgeEntry
from inbox_core.messages import OutboundReply
from inbox_core.triage import TriageSignals, decide
from tests.chatwoot.conftest import Stack, build_stack, message_payload, settings
from tests.chatwoot.fake import FakeChatwoot
from tests.helpers import bike_config, message

SECRET = "s" * 40


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def b64(data: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


class TestTokens:
    def test_a_session_round_trips(self) -> None:
        signer = TabSigner(SECRET, clock=Clock())
        token, minted = signer.mint_session(
            agent_id=5, account_id=1, inbox_ids=frozenset({1}), ttl=60
        )
        assert signer.verify_session(token, account_id=1) == minted
        assert minted.reviewer == "chatwoot-user:5"
        assert SECRET not in repr(signer)

    @pytest.mark.parametrize(
        "token",
        ["", "v1.a", "v2.a.b", "v1.!!!.???", "v1." + b64([1, 2]) + ".AAAA"],
    )
    def test_malformed_tokens(self, token: str) -> None:
        with pytest.raises(TabAuthError):
            TabSigner(SECRET).verify_session(token, account_id=1)

    def test_a_signed_token_with_missing_claims_is_malformed(self) -> None:
        signer = TabSigner(SECRET, clock=Clock())
        token = signer._sign("session", {"exp": 2_000_000})
        with pytest.raises(TabAuthError, match="malformed"):
            signer.verify_session(token, account_id=1)
        action = signer._sign("action", {"exp": 2_000_000})
        session = signer.mint_session(agent_id=5, account_id=1, inbox_ids=frozenset(), ttl=60)[1]
        with pytest.raises(TabAuthError, match="malformed"):
            signer.verify_action(action, session, conversation_id=1, draft_id=1)

    def test_an_action_token_is_not_a_session_and_the_reverse(self) -> None:
        signer = TabSigner(SECRET, clock=Clock())
        token, session = signer.mint_session(
            agent_id=5, account_id=1, inbox_ids=frozenset(), ttl=60
        )
        action = signer.mint_action(session, conversation_id=1, draft_id=2)
        with pytest.raises(TabAuthError, match="wrong kind"):
            signer.verify_session(action, account_id=1)
        with pytest.raises(TabAuthError, match="wrong kind"):
            signer.verify_action(token, session, conversation_id=1, draft_id=2)

    def test_a_session_for_another_account(self) -> None:
        signer = TabSigner(SECRET, clock=Clock())
        token, _ = signer.mint_session(agent_id=5, account_id=2, inbox_ids=frozenset(), ttl=60)
        with pytest.raises(TabAuthError, match="another account"):
            signer.verify_session(token, account_id=1)

    def test_an_action_never_outlives_its_session(self) -> None:
        clock = Clock()
        signer = TabSigner(SECRET, clock=clock)
        _, session = signer.mint_session(agent_id=5, account_id=1, inbox_ids=frozenset(), ttl=60)
        action = signer.mint_action(session, conversation_id=1, draft_id=2)
        clock.now += 61
        with pytest.raises(TabAuthError, match="expired"):
            signer.verify_action(action, session, conversation_id=1, draft_id=2)

    @pytest.mark.parametrize("ttl", [59, 8 * 3600 + 1])
    def test_session_length_is_bounded(self, ttl: int) -> None:
        with pytest.raises(ValueError, match="session"):
            TabSigner(SECRET).mint_session(agent_id=5, account_id=1, inbox_ids=frozenset(), ttl=ttl)

    def test_same_origin(self) -> None:
        assert same_origin("http://a.example/", "http://a.example")
        assert not same_origin("http://a.example:81", "http://a.example")
        assert not same_origin(None, "http://a.example")

    def test_the_limiter_window_slides_and_stays_bounded(self) -> None:
        now = [0.0]
        limiter = AttemptLimiter(limit=1, window=10, clock=lambda: now[0])
        assert limiter.allow("a")
        assert not limiter.allow("a")
        now[0] = 11
        assert limiter.allow("a")
        for n in range(10_001):
            limiter.allow(f"k{n}")
        now[0] = 30
        limiter.allow("fresh")
        assert len(limiter._attempts) <= 2


class TestSink:
    def test_a_thread_key_must_be_a_conversation_id(self) -> None:
        assert conversation_id_of("12") == 12
        with pytest.raises(ValueError, match="display id"):
            conversation_id_of("conv-1")

    def test_holding_sends_nothing(self) -> None:
        fake = FakeChatwoot()
        from inbox_core.chatwoot.api import ChatwootApi

        sink = ChatwootReplySink(ChatwootApi("http://c.test", 1, "t", transport=fake.transport()))
        reply = OutboundReply("4", "m", "x", "draft text", "en", "grounded_answer")
        assert sink.hold_for_review(reply) is None
        assert fake.writes == []

    def test_no_assignee_and_no_labels_do_nothing(self) -> None:
        fake = FakeChatwoot()
        fake.conversation(4)
        from inbox_core.chatwoot.api import ChatwootApi

        actions = ChatwootHandOff(ChatwootApi("http://c.test", 1, "t", transport=fake.transport()))
        request = HandOffRequest(
            "hand_off", "chatwoot", "4", "m", None, "x", "needs_admin", "r", (), "n"
        )
        actions.assign(request)
        actions.add_labels(request)
        assert fake.writes == []


class TestTheAssignsLabel:
    def request(self, purpose: str = "hand_off") -> HandOffRequest:
        return HandOffRequest(
            purpose,  # type: ignore[arg-type]
            "chatwoot",
            "4",
            "m",
            None,
            "x",
            "needs_admin",
            "r",
            ("handoff",),
            "n",
        )

    def actions(self, fake: FakeChatwoot, assignee: int | None) -> ChatwootHandOff:
        from inbox_core.chatwoot.api import ChatwootApi
        from tests.chatwoot.fake import BOT_TOKEN

        api = ChatwootApi("http://c.test", 1, BOT_TOKEN, transport=fake.transport())
        return ChatwootHandOff(api, assignee_id=assignee)

    def test_it_is_added_only_when_this_service_assigns(self) -> None:
        with_assignee, without = FakeChatwoot(), FakeChatwoot()
        for fake in (with_assignee, without):
            fake.conversation(4)
        self.actions(with_assignee, 5).add_labels(self.request())
        self.actions(without, None).add_labels(self.request())
        assert with_assignee.conversations[4]["labels"] == ["handoff", "inbox-core-assigns"]
        assert without.conversations[4]["labels"] == ["handoff"]


class TestARowsRuleAssignsItsHandOffs:
    """A hand-off whose Who answers row has a Chatwoot rule is that rule's alone."""

    ROW = "route-topic-reservation"

    def request(self, purpose: str = "hand_off", *labels: str) -> HandOffRequest:
        return HandOffRequest(
            purpose,  # type: ignore[arg-type]
            "chatwoot",
            "4",
            "m",
            None,
            "reservation",
            "needs_admin",
            "r",
            labels or ("handoff", "reservation", self.ROW),
            "n",
        )

    def actions(self, fake: FakeChatwoot, assignee: int | None, ruled: Any) -> ChatwootHandOff:
        from inbox_core.chatwoot.api import ChatwootApi
        from tests.chatwoot.fake import BOT_TOKEN

        api = ChatwootApi("http://c.test", 1, BOT_TOKEN, transport=fake.transport())
        return ChatwootHandOff(api, assignee_id=assignee, routed=ruled)

    def hand_off(
        self, fake: FakeChatwoot, assignee: int | None, ruled: Any, request: HandOffRequest
    ) -> None:
        fake.conversation(4)
        actions = self.actions(fake, assignee, ruled)
        actions.add_labels(request)
        actions.assign(request)

    def assigns(self, fake: FakeChatwoot) -> list[Any]:
        return [body for kind, _, body in fake.writes if kind == "assign"]

    def test_the_service_stands_aside_for_the_rule_even_with_a_deploy_assignee(self) -> None:
        fake = FakeChatwoot()
        self.hand_off(fake, 5, lambda: {self.ROW}, self.request())
        assert fake.conversations[4]["labels"] == [
            "handoff",
            "reservation",
            self.ROW,
            "inbox-core-routed",
        ]
        assert self.assigns(fake) == []

    def test_a_row_with_no_rule_goes_where_it_went_before(self) -> None:
        fake = FakeChatwoot()
        self.hand_off(fake, 5, lambda: {"route-topic-faq"}, self.request())
        assert fake.conversations[4]["labels"] == [
            "handoff",
            "reservation",
            self.ROW,
            "inbox-core-assigns",
        ]
        assert len(self.assigns(fake)) == 1

    def test_no_assignee_and_no_rule_leaves_the_seeded_rule_to_assign(self) -> None:
        fake = FakeChatwoot()
        self.hand_off(fake, None, lambda: set(), self.request())
        assert fake.conversations[4]["labels"] == ["handoff", "reservation", self.ROW]
        assert self.assigns(fake) == []

    def test_a_lookup_that_fails_changes_nothing(self) -> None:
        def broken() -> set[str]:
            raise ConnectionError("broker down")

        fake = FakeChatwoot()
        self.hand_off(fake, 5, broken, self.request())
        assert fake.conversations[4]["labels"][-1] == "inbox-core-assigns"
        assert len(self.assigns(fake)) == 1

    def test_a_held_draft_is_routed_too(self) -> None:
        fake = FakeChatwoot()
        request = self.request("review", "draft-pending", "faq", "route-topic-faq")
        self.hand_off(fake, 5, lambda: {"route-topic-faq"}, request)
        assert fake.conversations[4]["labels"][-1] == "inbox-core-routed"
        assert self.assigns(fake) == []

    def test_a_hand_off_whose_labels_failed_is_still_assigned(self) -> None:
        from inbox_core.chatwoot.api import ChatwootApi, ChatwootError
        from tests.chatwoot.fake import BOT_TOKEN

        fake = FakeChatwoot()
        fake.conversation(4)

        class Refusing(ChatwootApi):
            def add_labels(self, *_: Any, **__: Any) -> None:
                raise ChatwootError("add labels", 500)

        api = Refusing("http://c.test", 1, BOT_TOKEN, transport=fake.transport())
        actions = ChatwootHandOff(api, assignee_id=5, routed=lambda: {self.ROW})
        with pytest.raises(ChatwootError):
            actions.add_labels(self.request())
        actions.assign(self.request())
        assert len(self.assigns(fake)) == 1

    def test_a_later_hand_off_replaces_the_earlier_rows_labels_and_markers(self) -> None:
        fake = FakeChatwoot()
        fake.conversation(4)
        fake.conversations[4]["labels"] = [
            "vip",
            "route-planning",
            "handoff",
            "faq",
            "route-topic-faq",
            "inbox-core-routed",
            "inbox-core-assigns",
        ]
        actions = self.actions(fake, 5, lambda: set())
        actions.add_labels(self.request())
        assert fake.conversations[4]["labels"] == [
            "vip",
            "route-planning",
            "handoff",
            "faq",
            "reservation",
            self.ROW,
            "inbox-core-assigns",
        ]

    def test_a_retried_hand_off_whose_row_lost_its_rule_is_assigned_again(self) -> None:
        fake = FakeChatwoot()
        fake.conversation(4)
        ruled = {self.ROW}
        actions = self.actions(fake, 5, lambda: ruled)
        actions.add_labels(self.request())  # a check's message: assign never follows
        ruled.clear()
        actions.add_labels(self.request())
        actions.assign(self.request())
        assert len(self.assigns(fake)) == 1

    def test_only_one_remembered_hand_off_is_kept_per_conversation(self) -> None:
        fake = FakeChatwoot()
        fake.conversation(4)
        actions = self.actions(fake, 5, lambda: {self.ROW})
        for n in range(3):
            actions.add_labels(dataclasses.replace(self.request(), message_id=f"m{n}"))
        assert len(actions._routed_now) == 1


class TestWiring:
    def test_an_unknown_classifier_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(SettingsError, match="INBOX_CORE_CLASSIFIER"):
            build_service(settings(tmp_path), env={"INBOX_CORE_CLASSIFIER": "magic"})

    def test_litellm_is_the_default_and_needs_its_extra(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(sys.modules, "litellm", None)  # as if the extra were not installed
        with pytest.raises(ImportError, match="inbox-core\\[litellm\\]"):
            build_service(settings(tmp_path), env={})

    def test_the_model_and_its_gateway_come_from_the_environment(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[dict[str, Any]] = []

        def completion(**kwargs: Any) -> dict[str, Any]:
            calls.append(kwargs)
            if "response_format" in kwargs:
                content = json.dumps(
                    {
                        "category": "faq",
                        "language": "en",
                        "confidence": 0.95,
                        "asks_for_human": False,
                        "mentions_money_or_commitment": False,
                    }
                )
            else:
                content = "The library is open on Wednesdays from 5pm to 8pm."
            return {"choices": [{"message": {"content": content}}]}

        monkeypatch.setattr("inbox_core.adapters.litellm.load_completion", lambda: completion)
        stack = build_stack(
            tmp_path,
            env={
                "INBOX_CORE_CLASSIFIER": "litellm",
                "INBOX_CORE_MODEL": "litellm_proxy/demo-model",
                "INBOX_CORE_MODEL_API_BASE": "http://gateway.test:4000",
                "INBOX_CORE_MODEL_API_KEY": "sk-example-gateway-key",
            },
        )
        stack.visitor_says(40, 1, "When are you open?")
        assert len(calls) == 2
        for call in calls:
            assert call["model"] == "litellm_proxy/demo-model"
            assert call["api_base"] == "http://gateway.test:4000"
            assert call["api_key"] == "sk-example-gateway-key"
        assert stack.chatwoot.public_messages(40)
        stack.parts.store.close()

    def test_without_model_settings_the_default_model_is_called_directly(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from inbox_core.adapters.litellm import DEFAULT_MODEL

        calls: list[dict[str, Any]] = []

        def completion(**kwargs: Any) -> dict[str, Any]:
            calls.append(kwargs)
            raise ConnectionError("no network in tests")

        monkeypatch.setattr("inbox_core.adapters.litellm.load_completion", lambda: completion)
        stack = build_stack(tmp_path, env={"INBOX_CORE_CLASSIFIER": "litellm"})
        stack.visitor_says(41, 1, "When are you open?")
        assert calls
        for call in calls:
            assert call["model"] == DEFAULT_MODEL
            assert "api_base" not in call
            assert "api_key" not in call
        stack.parts.store.close()

    def test_the_model_timeout_comes_from_the_environment(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A gateway that falls back needs longer than one provider's wait."""
        calls: list[dict[str, Any]] = []

        def completion(**kwargs: Any) -> dict[str, Any]:
            calls.append(kwargs)
            raise ConnectionError("no network in tests")

        monkeypatch.setattr("inbox_core.adapters.litellm.load_completion", lambda: completion)
        stack = build_stack(
            tmp_path,
            env={"INBOX_CORE_CLASSIFIER": "litellm", "INBOX_CORE_MODEL_TIMEOUT": "25"},
        )
        stack.visitor_says(42, 1, "When are you open?")
        assert calls
        assert all(call["timeout"] == 25.0 for call in calls)
        stack.parts.store.close()

    def test_without_a_model_timeout_the_defaults_hold(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[dict[str, Any]] = []

        def completion(**kwargs: Any) -> dict[str, Any]:
            calls.append(kwargs)
            raise ConnectionError("no network in tests")

        monkeypatch.setattr("inbox_core.adapters.litellm.load_completion", lambda: completion)
        stack = build_stack(tmp_path, env={"INBOX_CORE_CLASSIFIER": "litellm"})
        stack.visitor_says(43, 1, "When are you open?")
        assert calls[0]["timeout"] == 10.0
        stack.parts.store.close()

    @pytest.mark.parametrize("value", ["soon", "0", "-5", "nan", "inf", "301"])
    def test_a_model_timeout_that_is_not_a_sensible_number_is_refused(
        self, tmp_path: Path, value: str
    ) -> None:
        with pytest.raises(SettingsError, match="INBOX_CORE_MODEL_TIMEOUT"):
            build_service(
                settings(tmp_path),
                env={"INBOX_CORE_CLASSIFIER": "litellm", "INBOX_CORE_MODEL_TIMEOUT": value},
            )

    def test_a_client_config_and_knowledge_from_files(self, tmp_path: Path) -> None:
        from inbox_core.examples.demo import EXAMPLE_DIR

        knowledge = tmp_path / "knowledge.md"
        knowledge.write_text("## KB-1 Opening hours\nWe open at nine.\n")
        parts = build_service(
            settings(tmp_path),
            env={
                "INBOX_CORE_CLASSIFIER": "example-keywords",
                "INBOX_CORE_CONFIG": str(EXAMPLE_DIR / "client.toml"),
                "INBOX_CORE_KNOWLEDGE": str(knowledge),
                "INBOX_CORE_AUDIT_PATH": str(tmp_path / "audit.jsonl"),
                "INBOX_CORE_MODE": "off",
            },
        )
        assert parts.pipeline.drafts.mode.value == "off"
        assert parts.service._titles == {"KB-1": "Opening hours"}
        parts.store.close()


def test_a_failing_agent_reply_does_not_fall_back(tmp_path: Path) -> None:
    stack: Stack = build_stack(tmp_path)

    def down(*args: object, **kwargs: object) -> object:
        raise ConnectionError("database unavailable")

    stack.parts.store.conversation_for = down  # type: ignore[method-assign,assignment]
    stack.chatwoot.conversation(30)
    stack.chatwoot.message(1, 30, "On it", message_type=1, sender_type="User")
    stack.webhook(message_payload(30, 1, "x", message_type="outgoing", sender_type="user"))
    assert stack.chatwoot.public_messages(30) == []
    assert stack.chatwoot.notes(30) == []
    stack.parts.store.close()


def test_an_unknown_asset_from_inside_is_a_404(tmp_path: Path) -> None:
    stack = build_stack(tmp_path)
    response = asyncio.run(stack.parts.service.draft_tab_asset(None, "x.js"))  # type: ignore[arg-type]
    assert response.status_code == 404
    stack.parts.store.close()


class TestTheMinimumRetrievalScore:
    """The service reads the client's ``knowledge.min_score``; unset, it stays 2.0."""

    def refusal(self, min_score: float | None, *, argument: float | None = None) -> str:
        config = dataclasses.replace(bike_config(), knowledge=KnowledgePolicy(min_score=min_score))
        retriever = InMemoryRetriever(
            (KnowledgeEntry("KB-01", "Opening hours", "We open at 9am on Saturdays."),)
        )
        handlers = default_handlers(config, retriever, ExtractiveGenerator(), min_score=argument)
        signals = TriageSignals("faq", "en", 0.9, False, False, "test")
        # No word of this question is in the knowledge, so nothing scores.
        request = HandlerRequest(
            message("Do you sell kites?"), decide(signals, config.triage), config
        )
        result = handlers.for_category("faq").handle(request)
        assert result.outcome == "hand_off"
        return result.reason

    def test_unset_it_is_the_old_default(self) -> None:
        assert DEFAULT_MIN_SCORE == 2.0
        assert self.refusal(None) == "no knowledge entry scored at least 2.00"

    def test_the_client_setting_is_used(self) -> None:
        assert self.refusal(5.0) == "no knowledge entry scored at least 5.00"

    def test_an_operator_argument_wins_over_the_client_setting(self) -> None:
        assert self.refusal(5.0, argument=3.0) == "no knowledge entry scored at least 3.00"
