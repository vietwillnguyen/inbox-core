"""A visitor who writes again after a hand-off, over a fake Chatwoot.

The conversation that prompted this, replayed on Instagram with made-up text
where it was not the visitor's own words: the visitor asked how to volunteer
(answered), then "are you an AI" (handed off, with the holding message, because
the generator found nothing in the knowledge to answer it from), then wrote
twice more, the second time 18 hours later, and nobody answered either: after a
hand-off the assistant stays silent until a person replies, and nobody did.

Two changes cover it. "Are you a bot?" and its Vietnamese forms get a fixed,
honest answer without a model call (:mod:`inbox_core.fixed_replies`). And when the
visitor writes after a hand-off that nobody has answered for
``delivery.reengage_after_hours`` (12 by default), the assistant steps back in
once: it answers if its normal rules can, and otherwise sends a short note
that the visitor has not been forgotten and hands the conversation to a person
again, which starts a new quiet period.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from inbox_core.examples.demo import EXAMPLE_DIR
from inbox_core.handlers import GenerationRequest
from inbox_core.prompts import REFUSAL_SENTINEL
from tests.chatwoot.conftest import Stack, build_stack, message_payload, resolved_payload
from tests.chatwoot.test_instagram import on_instagram

HOUR = 3600
HOLDING = "A volunteer will read your message"
IDENTITY = "automated assistant for Brambleford Tool Library"
STILL_WAITING = "We have not forgotten you"


def later(stack: Stack, hours: float) -> None:
    """Move the service's clock, and so Chatwoot's and the store's, forward."""
    stack.clock.offset += hours * HOUR


def decisions(stack: Stack) -> list[str]:
    return [str(record.decision) for record in stack.audit.records]


def public(stack: Stack, conversation_id: int) -> list[str]:
    return stack.chatwoot.public_messages(conversation_id)


def person_replies(stack: Stack, conversation_id: int, message_id: int) -> None:
    """A person answers in Chatwoot's dashboard, and Chatwoot tells the bot."""
    stack.chatwoot.message(
        message_id, conversation_id, "Hello, how can I help?", message_type=1, sender_type="User"
    )
    stack.webhook(
        message_payload(
            conversation_id, message_id, "x", message_type="outgoing", sender_type="user"
        )
    )


def handed_off(stack: Stack, conversation_id: int, message_id: int) -> None:
    """A message the example's rules give to a person: a damaged tool."""
    on_instagram(
        stack, conversation_id, message_id, "The drill I borrowed is broken and smells of smoke."
    )
    assert decisions(stack)[-1] == "handed_off"
    assert any(HOLDING in text for text in public(stack, conversation_id))


def with_delivery(tmp_path: Path, line: str) -> Path:
    """The worked example's configuration with one more ``[delivery]`` line."""
    text = (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
    path = tmp_path / "client.toml"
    path.write_text(text.replace("\n[delivery]\n", f"\n[delivery]\n{line}\n", 1))
    return path


@contextmanager
def configured(tmp_path: Path, line: str) -> Iterator[Stack]:
    """A stack whose client adds ``line`` to the worked example's ``[delivery]``."""
    built = build_stack(tmp_path, env={"INBOX_CORE_CONFIG": str(with_delivery(tmp_path, line))})
    try:
        yield built
    finally:
        built.parts.store.close()


@dataclass
class Declining:
    """A generator that, like the live model that day, finds nothing to answer from."""

    name: str = "declining"
    asked: list[str] = field(default_factory=list)

    def generate(self, request: GenerationRequest) -> str:
        self.asked.append(request.question)
        return REFUSAL_SENTINEL


class TestTheConversation:
    def test_the_identity_question_is_answered_and_a_silence_is_broken_once(
        self, tmp_path: Path
    ) -> None:
        generator = Declining()
        stack = build_stack(tmp_path, generator=generator)
        # A template answers this one, as the live knowledge answered "How can I volunteer".
        on_instagram(stack, 40, 600, "How do I join as a member?")
        assert decisions(stack) == ["answered"]

        on_instagram(stack, 40, 601, "are you an AI")
        record = stack.audit.records[-1]
        # Before the fix: handed off, "the generator found the context insufficient".
        assert (record.decision, record.handler, record.tags) == (
            "answered",
            "identity",
            ("identity:en",),
        )
        assert generator.asked == []
        assert IDENTITY in public(stack, 40)[-1]
        assert "a person" in public(stack, 40)[-1]
        assert "handoff" not in stack.chatwoot.conversations[40]["labels"]

        later(stack, 0.05)
        on_instagram(stack, 40, 602, "alo bạn có thể gúip tôi k")
        assert decisions(stack)[-1] == "handed_off"
        sent = len(public(stack, 40))

        later(stack, 18)
        on_instagram(stack, 40, 603, "bạn ơi")
        record = stack.audit.records[-1]
        # Before the fix: left_for_person, and nothing sent.
        assert record.decision == "handed_off"
        assert "reengaged" in record.tags
        assert record.reason.startswith("nobody replied within 12 hours of the hand-off")
        assert len(public(stack, 40)) == sent + 1
        assert STILL_WAITING in public(stack, 40)[-1]
        assert any("stepped back in" in note for note in stack.chatwoot.notes(40))

        later(stack, 0.1)
        on_instagram(stack, 40, 604, "???")
        # At most once per quiet period: the step-in handed it off again.
        assert decisions(stack)[-1] == "left_for_person"
        assert len(public(stack, 40)) == sent + 1


class TestSteppingBackIn:
    def test_a_question_the_rules_can_answer_is_answered_and_the_hand_off_stays(
        self, stack: Stack
    ) -> None:
        handed_off(stack, 41, 610)
        later(stack, 13)
        on_instagram(stack, 41, 611, "What are your opening hours?")
        record = stack.audit.records[-1]
        assert (record.decision, record.tags[-1]) == ("answered", "reengaged")
        assert "Wednesdays from 5pm to 8pm" in public(stack, 41)[-1]
        assert stack.parts.pipeline.is_paused("chatwoot", "41")
        assert any("stepped back in" in note for note in stack.chatwoot.notes(41))
        later(stack, 0.1)
        on_instagram(stack, 41, 612, "What are your opening hours?")
        record = stack.audit.records[-1]
        assert (record.decision, record.tags[-1]) == ("answered", "reengaged")

    def test_within_the_quiet_period_the_bot_stays_silent(self, stack: Stack) -> None:
        handed_off(stack, 42, 620)
        later(stack, 11.9)
        on_instagram(stack, 42, 621, "What are your opening hours?")
        assert decisions(stack)[-1] == "left_for_person"
        assert len(public(stack, 42)) == 1

    def test_a_person_who_replied_in_time_keeps_the_conversation(self, stack: Stack) -> None:
        handed_off(stack, 43, 630)
        later(stack, 1)
        person_replies(stack, 43, 631)
        later(stack, 18)
        on_instagram(stack, 43, 632, "What are your opening hours?")
        assert decisions(stack)[-1] == "left_for_person"
        assert public(stack, 43) == [public(stack, 43)[0]]

    def test_a_retried_webhook_steps_in_once(self, stack: Stack) -> None:
        handed_off(stack, 44, 640)
        later(stack, 13)
        on_instagram(stack, 44, 641, "hello?")
        sent = len(public(stack, 44))
        # Chatwoot delivers the same message again (a new delivery id).
        stack.webhook(message_payload(44, 641, "hello?"))
        assert decisions(stack)[-1] == "duplicate"
        assert len(public(stack, 44)) == sent

    def test_zero_hours_turns_it_off(self, tmp_path: Path) -> None:
        with configured(tmp_path, "reengage_after_hours = 0") as stack:
            handed_off(stack, 46, 660)
            later(stack, 48)
            on_instagram(stack, 46, 661, "What are your opening hours?")
            assert decisions(stack)[-1] == "left_for_person"

    def test_the_client_sets_the_quiet_period(self, tmp_path: Path) -> None:
        with configured(tmp_path, "reengage_after_hours = 2") as stack:
            handed_off(stack, 47, 670)
            later(stack, 1.9)
            on_instagram(stack, 47, 671, "hello?")
            assert decisions(stack)[-1] == "left_for_person"
            later(stack, 0.2)
            on_instagram(stack, 47, 672, "What are your opening hours?")
            assert decisions(stack)[-1] == "answered"

    def test_the_client_writes_the_note(self, tmp_path: Path) -> None:
        line = 'still_waiting = { en = "Still here: someone will reply soon." }'
        with configured(tmp_path, line) as stack:
            handed_off(stack, 48, 680)
            later(stack, 13)
            on_instagram(stack, 48, 681, "hello??")
            assert public(stack, 48)[-1] == "Still here: someone will reply soon."


class TestAResolvedConversation:
    def test_a_new_message_after_a_resolution_is_the_bots_again(self, stack: Stack) -> None:
        # Chatwoot's auto-resolve (or a person) resolves a handed-off
        # conversation; the visitor's next message reopens it in the bot's
        # queue (Message#reopen_resolved_conversation), whenever it comes.
        handed_off(stack, 49, 690)
        stack.chatwoot.conversations[49]["status"] = "resolved"
        stack.webhook(resolved_payload(49))
        later(stack, 1)
        stack.chatwoot.conversations[49]["status"] = "pending"
        on_instagram(stack, 49, 691, "What are your opening hours?")
        assert decisions(stack)[-1] == "answered"
        assert "Wednesdays from 5pm to 8pm" in public(stack, 49)[-1]
