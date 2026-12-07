"""A reply never tells someone they are accepted, approved or have a place.

The shape comes from a real case: a visitor listed their skills and asked
whether they could help with the organisation's social media, and an answer
written from the whole knowledge base opened with "Yes!" as if they were
already in. Who is taken on is a person's decision. The check and the rule
apply to whole-knowledge answering only; answering from retrieved passages is
unchanged. Made-up text only.
"""

from __future__ import annotations

import dataclasses

import pytest

from inbox_core.acceptance import states_acceptance
from inbox_core.config import ClientConfig, KnowledgePolicy
from inbox_core.handlers import (
    GenerationRequest,
    GroundedAnswer,
    HandlerRequest,
)
from inbox_core.knowledge import InMemoryRetriever, KnowledgeEntry
from inbox_core.prompts import CITATION_MARKER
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


def whole_config() -> ClientConfig:
    return dataclasses.replace(bike_config(), knowledge=KnowledgePolicy(answering="whole"))


def answer(text: str, *, whole: bool = True) -> tuple[str, str]:
    config = whole_config() if whole else bike_config()
    if whole:
        handler = GroundedAnswer.whole_knowledge(config, ENTRIES, Says(text))
    else:
        handler = GroundedAnswer(InMemoryRetriever(ENTRIES), Says(text), min_score=0.1)
    decision = TriageDecision("faq", "en", 0.9, False, False, "test", tier="auto_answer")
    result = handler.handle(HandlerRequest(message(OFFER), decision, config))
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
    "Yes, you're accepted, and when you arrive we will meet you.",
    "Yes, you are accepted and when you arrive we will meet you.",
    "Great news, you have been approved so if you have questions just ask.",
    "You are accepted when you want to start.",
    "When you applied last week, you were accepted.",
    "If you asked about it, yes, you are accepted to the team.",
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
            "Yes! You're accepted onto the newsletter team. Fill in the volunteer form.\n"
            f"{CITATION_MARKER} [newsletter-role]"
        )
        assert (outcome, reason) == ("hand_off", "the answer says someone is accepted")

    def test_saying_how_to_apply_is_answered(self) -> None:
        outcome, reason = answer(f"{NOT_ACCEPTING[0]}\n{CITATION_MARKER} [newsletter-role]")
        assert outcome == "reply", reason

    def test_retrieval_answering_is_not_checked(self) -> None:
        outcome, reason = answer(
            "Yes! You're accepted onto the newsletter team. Fill in the volunteer form.",
            whole=False,
        )
        assert outcome == "reply", reason
