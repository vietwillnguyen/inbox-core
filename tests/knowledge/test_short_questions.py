"""A short question that names what an entry answers finds it, however common its words.

Visitors ask "How can I volunteer?", which is one search term once stop words
are left out. When that term appears in most entries, BM25 gives it little
weight, so no entry can reach an absolute minimum score, even the entry whose
title or keywords are that very question.
"""

from __future__ import annotations

from typing import Any

import pytest

from inbox_core.handlers import GenerationRequest, GroundedAnswer, HandlerRequest
from inbox_core.knowledge import InMemoryRetriever, KnowledgeEntry
from inbox_core.triage import TriageDecision
from tests.helpers import bike_config, message

MIN_SCORE = 3.0
"""A strict minimum score for this small corpus, as a real client sets one for its own."""

# "volunteer" is in every entry, as in a volunteer-run organisation's knowledge.
ENTRIES = (
    KnowledgeEntry(
        "how-to-volunteer",
        "How do I sign up to volunteer?",
        "Fill in the volunteer form on our website; volunteer shifts run every Saturday.",
        keywords=("volunteer", "how can I volunteer", "sign up", "tình nguyện"),
    ),
    KnowledgeEntry(
        "volunteer-pay",
        "Is volunteering paid?",
        "Volunteer roles are unpaid. Every volunteer gets free workshop time.",
        keywords=("volunteer pay", "paid"),
    ),
    KnowledgeEntry(
        "tools",
        "What tools do volunteers use?",
        "Volunteers use the workshop's stands and spanners; volunteer leads keep the key.",
    ),
    KnowledgeEntry(
        "hours",
        "When is the workshop open?",
        "The workshop is open to volunteers and visitors from 9am to 6pm.",
        keywords=("when", "opening hours"),
    ),
    KnowledgeEntry(
        "donate",
        "How can I give money?",
        "Donations buy spare parts, which volunteers fit to donated bicycles.",
        keywords=("donate", "how can I donate"),
    ),
    KnowledgeEntry(
        "team",
        "Meet the volunteer team",
        "Our volunteer team repairs bicycles for families; a volunteer coordinator runs it.",
    ),
)

SHORT_VOLUNTEER_QUESTIONS = (
    "How can I volunteer?",
    "how do I volunteer",
    "Volunteer",
    "Hi! How can I volunteer, please?",
    "Tình nguyện?",
)


def top(query: str) -> tuple[str, float, bool]:
    passage = InMemoryRetriever(ENTRIES).search(query, limit=1)[0]
    return passage.entry.id, passage.score, passage.phrase_match


class TestTheGap:
    """Why a score alone cannot tell a short on-topic question from noise."""

    def test_a_one_term_question_cannot_reach_the_minimum_score(self) -> None:
        found = InMemoryRetriever(ENTRIES).search("How can I volunteer?", limit=len(ENTRIES))
        assert len(found) == len(ENTRIES)
        assert max(passage.score for passage in found) < MIN_SCORE

    def test_a_longer_question_on_the_same_subject_does(self) -> None:
        entry_id, score, _ = top("I want to volunteer, how do I sign up?")
        assert entry_id == "how-to-volunteer"
        assert score >= MIN_SCORE


class TestPhraseMatch:
    @pytest.mark.parametrize("query", SHORT_VOLUNTEER_QUESTIONS)
    def test_a_question_that_is_one_of_an_entry_keywords_matches_it(self, query: str) -> None:
        assert top(query)[0] == "how-to-volunteer"
        assert top(query)[2] is True

    def test_a_question_that_is_an_entry_title_matches_it(self) -> None:
        # Stop words aside, the same words in any order.
        assert top("give money how can I?")[0::2] == ("donate", True)

    def test_a_phrase_match_ranks_first_whatever_its_score(self) -> None:
        found = InMemoryRetriever(ENTRIES).search("When?", limit=len(ENTRIES))
        assert [passage.entry.id for passage in found] == ["hours"]
        assert found[0].phrase_match

    def test_only_the_entries_that_declare_the_phrase_match(self) -> None:
        found = InMemoryRetriever(ENTRIES).search("How can I volunteer?", limit=len(ENTRIES))
        assert [p.entry.id for p in found if p.phrase_match] == ["how-to-volunteer"]

    def test_part_of_a_phrase_is_not_a_match(self) -> None:
        # "volunteer pay" is the pay entry's keyword; "pay" alone is not.
        found = InMemoryRetriever(ENTRIES).search("pay", limit=len(ENTRIES))
        assert not any(passage.phrase_match for passage in found)

    def test_a_phrase_with_more_words_is_not_a_match(self) -> None:
        assert top("volunteer pay")[0::2] == ("volunteer-pay", True)
        assert top("Can I volunteer for pay on weekends?")[2] is False

    @pytest.mark.parametrize(
        "query",
        [
            "I want to volunteer, how do I sign up?",
            "Can my volunteer team borrow your workshop on Sunday?",
            "Do volunteers get a discount on parts?",
        ],
    )
    def test_a_longer_question_is_scored_as_before(self, query: str) -> None:
        found = InMemoryRetriever(ENTRIES).search(query, limit=len(ENTRIES))
        assert not any(passage.phrase_match for passage in found)

    @pytest.mark.parametrize("query", ["How can I?", "Hi, thanks!", "?", ""])
    def test_stop_words_and_greetings_alone_match_nothing(self, query: str) -> None:
        found = InMemoryRetriever(ENTRIES).search(query, limit=len(ENTRIES))
        assert not any(passage.phrase_match for passage in found)

    def test_scores_are_unchanged(self) -> None:
        # A phrase match changes the order and the flag, never a BM25 score:
        # an unknown word adds nothing to a score but spoils the phrase.
        retriever = InMemoryRetriever(ENTRIES)
        matched = retriever.search("How can I volunteer?", limit=len(ENTRIES))
        plain = retriever.search("volunteer xyzzy", limit=len(ENTRIES))
        assert not any(passage.phrase_match for passage in plain)
        assert {p.entry.id: p.score for p in matched} == {p.entry.id: p.score for p in plain}


class RecordingGenerator:
    name = "recording"

    def __init__(self) -> None:
        self.seen: list[GenerationRequest] = []

    def generate(self, request: GenerationRequest) -> str:
        self.seen.append(request)
        return "Fill in the volunteer form on our website."


def ask(text: str, **kwargs: Any) -> tuple[Any, RecordingGenerator]:
    generator = RecordingGenerator()
    handler = GroundedAnswer(
        InMemoryRetriever(ENTRIES), generator, min_score=kwargs.pop("min_score", MIN_SCORE)
    )
    decision = TriageDecision("faq", "en", 0.9, False, False, "test", tier="auto_answer")
    request = HandlerRequest(message=message(text), decision=decision, config=bike_config())
    return handler.handle(request), generator


class TestGroundedAnswer:
    @pytest.mark.parametrize("text", SHORT_VOLUNTEER_QUESTIONS)
    def test_a_short_question_is_answered_from_the_entry_it_names(self, text: str) -> None:
        result, generator = ask(text)
        assert result.outcome == "reply", result.reason
        assert [source.id for source in result.sources] == ["how-to-volunteer"]
        assert result.sources[0].phrase_match
        # Only the matched entry is context: the weak matches beside it are not.
        assert [p.entry.id for p in generator.seen[0].passages] == ["how-to-volunteer"]

    @pytest.mark.parametrize(
        "text",
        [
            "Can my volunteer team borrow your workshop on Sunday?",
            "Do volunteers get a discount on parts?",
            "pay",
        ],
    )
    def test_a_weak_match_is_still_handed_to_a_person(self, text: str) -> None:
        result, generator = ask(text)
        assert result.outcome == "hand_off"
        assert result.reason == f"no knowledge entry scored at least {MIN_SCORE:.2f}"
        assert generator.seen == []

    def test_a_passage_that_clears_the_minimum_score_is_used_as_before(self) -> None:
        result, _ = ask("I want to volunteer, how do I sign up?")
        assert result.outcome == "reply"
        assert result.sources[0].id == "how-to-volunteer"
        assert not result.sources[0].phrase_match
