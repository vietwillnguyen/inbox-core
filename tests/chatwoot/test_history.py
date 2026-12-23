"""The conversation so far, read from Chatwoot (H-3: read it, never log it, fail closed).

A bot's token cannot list messages (``BOT_ACCESSIBLE_ENDPOINTS``), so history
needs an agent's token. The fake answers 401 to a bot there, as Chatwoot does.
Made-up words only.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest

from inbox_core.chatwoot.api import ChatwootApi
from inbox_core.chatwoot.history import ChatwootHistory
from inbox_core.chatwoot.settings import ChatwootSettings, SettingsError
from inbox_core.config import HistoryPolicy, load_config
from inbox_core.history import HistoryUnavailable
from inbox_core.messages import HistoryTurn
from inbox_core.testing.fakes import FakeClassifier, signals
from inbox_core.triage import TriageSignals
from tests.chatwoot.conftest import build_stack
from tests.chatwoot.fake import ACCOUNT, AGENT_TOKEN, BOT_TOKEN, FakeChatwoot
from tests.chatwoot.test_operations import env
from tests.helpers import message

CONVERSATION = 7


def reader(chatwoot: FakeChatwoot, token: str = AGENT_TOKEN) -> ChatwootHistory:
    return ChatwootHistory(
        ChatwootApi("http://chatwoot.test", ACCOUNT, token, transport=chatwoot.transport())
    )


def asking(message_id: int) -> Any:
    return dataclasses.replace(
        message("And on Sunday?", message_id=str(message_id)), thread_key=str(CONVERSATION)
    )


@pytest.fixture
def talk() -> FakeChatwoot:
    chatwoot = FakeChatwoot()
    chatwoot.conversation(CONVERSATION)
    chatwoot.message(1, CONVERSATION, "What time do you open?")
    chatwoot.message(2, CONVERSATION, "We open at nine.", message_type=1, sender_type="AgentBot")
    chatwoot.message(3, CONVERSATION, "Sorry, I meant Sunday.")
    chatwoot.message(4, CONVERSATION, "Staff only: check the rota", message_type=1, private=True)
    chatwoot.message(5, CONVERSATION, "Hi, Sunday is closed.", message_type=1, sender_type="User")
    chatwoot.message(6, CONVERSATION, "A typed reply", message_type=1, echo=True)
    chatwoot.message(7, CONVERSATION, "Conversation was assigned", message_type=2)
    chatwoot.message(8, CONVERSATION, "And on Sunday?")
    return chatwoot


class TestWhoSaidWhat:
    def test_earlier_messages_come_back_oldest_first_by_who_wrote_them(
        self, talk: FakeChatwoot
    ) -> None:
        turns = reader(talk).earlier(asking(8))
        assert turns == (
            HistoryTurn("customer", "What time do you open?"),
            HistoryTurn("assistant", "We open at nine."),
            HistoryTurn("customer", "Sorry, I meant Sunday."),
            HistoryTurn("staff", "Hi, Sunday is closed."),
            HistoryTurn("staff", "A typed reply"),
        )

    def test_the_message_being_handled_and_later_ones_are_not_history(
        self, talk: FakeChatwoot
    ) -> None:
        talk.message(9, CONVERSATION, "A later message")
        texts = [turn.text for turn in reader(talk).earlier(asking(3))]
        assert texts == ["What time do you open?", "We open at nine."]

    def test_private_notes_and_activity_are_never_part_of_the_conversation(
        self, talk: FakeChatwoot
    ) -> None:
        texts = [turn.text for turn in reader(talk).earlier(asking(8))]
        assert "Staff only: check the rota" not in texts
        assert "Conversation was assigned" not in texts

    def test_only_the_latest_twenty_messages_are_listed_by_chatwoot(self) -> None:
        chatwoot = FakeChatwoot()
        chatwoot.conversation(CONVERSATION)
        for n in range(1, 31):
            chatwoot.message(n, CONVERSATION, f"question {n}")
        turns = reader(chatwoot).earlier(asking(31))
        assert turns[0].text == "question 11"
        assert len(turns) == 20


class TestWhatsAppWordsChatwootWrote:
    """Chatwoot v4.20.3 writes a placeholder, a Flow text and a shared contact's name itself."""

    def test_are_no_words_of_the_customers_in_the_history(self) -> None:
        chatwoot = FakeChatwoot()
        chatwoot.conversation(CONVERSATION, channel="Channel::Whatsapp")
        chatwoot.message(
            1, CONVERSATION, "This message is unavailable.", attributes={"is_unsupported": True}
        )
        chatwoot.message(
            2,
            CONVERSATION,
            "Submitted a flow response",
            attributes={"whatsapp_flow_response": {"name": "intake"}},
        )
        chatwoot.message(3, CONVERSATION, "Example Neighbour", attachments=1, file_type="contact")
        chatwoot.message(4, CONVERSATION, "What time do you open?")
        chatwoot.message(5, CONVERSATION, "And on Sunday?")
        turns = reader(chatwoot).earlier(dataclasses.replace(asking(5), channel_kind="whatsapp"))
        assert [turn.text for turn in turns] == ["", "", "", "What time do you open?"]


class TestWhenChatwootRefuses:
    def test_a_bots_token_cannot_list_messages_so_the_history_is_unavailable(
        self, talk: FakeChatwoot
    ) -> None:
        with pytest.raises(HistoryUnavailable):
            reader(talk, BOT_TOKEN).earlier(asking(8))

    def test_chatwoot_being_down_is_unavailable_and_names_no_message(
        self, talk: FakeChatwoot
    ) -> None:
        talk.down = True
        with pytest.raises(HistoryUnavailable) as caught:
            reader(talk).earlier(asking(8))
        assert "What time" not in str(caught.value)

    def test_a_message_with_no_conversation_number_is_unavailable(self, talk: FakeChatwoot) -> None:
        odd = dataclasses.replace(asking(8), thread_key="not-a-number")
        with pytest.raises(HistoryUnavailable):
            reader(talk).earlier(odd)


def with_history(tmp_path: Path, replies: int = 5) -> Any:
    from inbox_core.examples.demo import EXAMPLE_DIR

    base = load_config(EXAMPLE_DIR / "client.toml")
    delivery = dataclasses.replace(base.delivery, max_bot_replies_per_conversation=replies)
    return dataclasses.replace(base, delivery=delivery, history=HistoryPolicy(turns=6))


class TestTheServiceReadsTheConversation:
    def test_a_follow_up_after_an_answer_that_missed_goes_to_a_person(self, tmp_path: Path) -> None:
        unhelpful: TriageSignals = dataclasses.replace(signals("faq"), says_unhelpful=True)
        classifier = FakeClassifier(by_message={"200": unhelpful}, default=signals("faq"))
        stack = build_stack(
            tmp_path,
            config=with_history(tmp_path),
            classifier=classifier,
            history_token=AGENT_TOKEN,
        )
        try:
            stack.chatwoot.records_sends = True
            first = stack.visitor_says(CONVERSATION, 10, "What time do you open?")
            assert first.status_code == 200
            assert stack.chatwoot.public_messages(CONVERSATION)
            stack.visitor_says(CONVERSATION, 200, "That did not help.")
            records = stack.audit.records
            assert [r.decision for r in records[-2:]] == ["answered", "handed_off"]
            assert records[-1].follow_up == ("says_unhelpful",)
            assert records[-1].history_answers == 1
        finally:
            stack.parts.store.close()

    def test_a_history_that_cannot_be_read_hands_off_instead_of_guessing(
        self, tmp_path: Path
    ) -> None:
        stack = build_stack(
            tmp_path,
            config=with_history(tmp_path),
            classifier=FakeClassifier(default=signals("faq")),
            history_token="a-token-chatwoot-does-not-know",
        )
        try:
            stack.visitor_says(CONVERSATION, 10, "What time do you open?")
            record = stack.audit.records[-1]
            assert record.decision == "handed_off"
            assert record.reason == "the conversation so far could not be read"
        finally:
            stack.parts.store.close()

    def test_history_without_its_token_stops_the_service_at_start(self, tmp_path: Path) -> None:
        with pytest.raises(SettingsError, match="CHATWOOT_HISTORY_TOKEN"):
            build_stack(tmp_path, config=with_history(tmp_path))


class TestTheToken:
    def test_the_token_is_read_from_the_environment_and_never_shown(self, tmp_path: Path) -> None:
        found = ChatwootSettings.from_env(env(tmp_path, CHATWOOT_HISTORY_TOKEN=AGENT_TOKEN))
        assert found.history_token == AGENT_TOKEN
        assert AGENT_TOKEN not in repr(found)

    def test_it_is_optional_for_a_client_that_reads_no_history(self, tmp_path: Path) -> None:
        assert ChatwootSettings.from_env(env(tmp_path)).history_token == ""
