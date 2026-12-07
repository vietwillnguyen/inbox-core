"""A reply never tells someone they are accepted, approved or have a place.

The shape comes from a real case: a visitor listed their skills and asked
whether they could help with the organisation's social media, and an answer
written from the whole knowledge base opened with "Yes!" as if they were
already in. Who is taken on is a person's decision. Made-up text only.
"""

from __future__ import annotations

import pytest

from inbox_core.acceptance import states_acceptance
from inbox_core.handlers import (
    GenerationRequest,
    GroundedAnswer,
    HandlerRequest,
)
from inbox_core.knowledge import InMemoryRetriever, KnowledgeEntry
from inbox_core.prompts import render_answer_instructions
from inbox_core.triage import TriageDecision
from tests.helpers import bike_config, message

OFFER = "I can paint murals and run craft workshops. Can I help with your newsletter?"

ENTRIES = (
    KnowledgeEntry(
        "newsletter-role",
        "Newsletter editor",
        "We are looking for a newsletter editor. To apply, fill in the volunteer form "
        "and say which role you want; the volunteer lead reviews every form.",
        keywords=("newsletter", "help", "volunteer role"),
    ),
)


class Says:
    name = "says"

    def __init__(self, text: str) -> None:
        self.text = text

    def generate(self, request: GenerationRequest) -> str:
        return self.text


def answer(text: str, *, language: str = "en") -> tuple[str, str]:
    handler = GroundedAnswer(InMemoryRetriever(ENTRIES), Says(text), min_score=0.1)
    decision = TriageDecision("faq", language, 0.9, False, False, "test", tier="auto_answer")
    result = handler.handle(HandlerRequest(message(OFFER), decision, bike_config()))
    return result.outcome, result.reason


ACCEPTING = [
    "Yes! You're accepted onto the newsletter team. We'll be in touch.",
    "Great news, you have been approved as our newsletter editor.",
    "You are now signed up to help with the newsletter!",
    "Your place on the newsletter team is confirmed.",
    "Your application has been approved.",
    "Welcome to the team! Send us your first draft.",
    "Welcome aboard, we love murals.",
    "You've got the role. Thanks for offering!",
    "We'd be happy to accept you as our newsletter editor.",
    "We will take you on as an editor.",
    "You can start right away with the next issue.",
    "You\N{RIGHT SINGLE QUOTATION MARK}re on the team now.",
    "Bạn đã được chấp nhận làm biên tập viên bản tin.",
    "Chúc mừng bạn đã trúng tuyển!",
    "Chào mừng bạn gia nhập đội ngũ tình nguyện viên.",
    "chao mung ban den voi doi tinh nguyen vien",
    "Bạn đã có chỗ trong nhóm bản tin.",
]

NOT_ACCEPTING = [
    "Thank you for offering! To apply, fill in the volunteer form and say which role "
    "you want; the volunteer lead reviews every form.",
    "Once you are signed up, you can pick the sessions you can make.",
    "After you're accepted, the volunteer lead will share the schedule.",
    "If your application is approved, the lead will tell you.",
    "We accept donations by bank transfer.",
    "You can start by filling in the volunteer form.",
    "Chào mừng bạn đến với Vietnam Hearts! Hãy điền vào mẫu đơn tình nguyện.",
    "Sau khi bạn được duyệt, trưởng nhóm sẽ liên hệ.",
    "You are welcome to apply through the volunteer form.",
]


class TestTheCheck:
    @pytest.mark.parametrize("text", ACCEPTING)
    def test_a_reply_that_says_someone_is_in_is_caught(self, text: str) -> None:
        assert states_acceptance(text)

    @pytest.mark.parametrize("text", NOT_ACCEPTING)
    def test_how_to_apply_and_conditions_are_not_claims(self, text: str) -> None:
        assert not states_acceptance(text)


class TestGroundedAnswer:
    def test_the_overreach_is_handed_to_a_person(self) -> None:
        outcome, reason = answer(
            "Yes! You're accepted onto the newsletter team. Fill in the volunteer form."
        )
        assert (outcome, reason) == ("hand_off", "the answer says someone is accepted")

    def test_saying_how_to_apply_is_answered(self) -> None:
        outcome, reason = answer(NOT_ACCEPTING[0])
        assert outcome == "reply", reason


class TestTheRules:
    """A bare "Yes!" implies what the check cannot read; the answer rules forbid it."""

    def test_the_rules_forbid_saying_or_suggesting_acceptance(self) -> None:
        rules = render_answer_instructions(bike_config(), "en")
        assert (
            "Never say or suggest that the sender, or anyone, is accepted, approved, chosen, "
            "hired or signed up, or has a place or a role." in rules
        )
        assert "do not answer yes, and do not say you would love, welcome or be glad" in rules
