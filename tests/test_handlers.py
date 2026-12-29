"""Handlers as a named, pluggable step, and the three built-ins."""

from __future__ import annotations

import dataclasses
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from inbox_core.adapters.litellm import LiteLLMGenerator
from inbox_core.config import ConfigError, KnowledgePolicy
from inbox_core.handlers import (
    ExtractiveGenerator,
    GenerationRequest,
    GroundedAnswer,
    Handler,
    HandlerRegistry,
    HandlerRequest,
    HandlerResult,
    HandOff,
    Retrieved,
    Source,
    Template,
)
from inbox_core.knowledge import (
    InMemoryRetriever,
    KnowledgeEntry,
    Passage,
    Retriever,
    load_markdown_knowledge,
)
from inbox_core.prompts import REFUSAL_SENTINEL, render_answer_instructions
from inbox_core.triage import TriageDecision
from tests.helpers import bike_config, message

CONFIG = bike_config()

ENTRIES = (
    KnowledgeEntry("KB-01", "Opening hours", "We are open Tuesday to Saturday, 9am to 6pm."),
    KnowledgeEntry(
        "KB-02",
        "Flat tyre repair",
        "We fix flat tyres while you wait, usually in twenty minutes.",
        keywords=("pinchazo", "rueda"),
    ),
    KnowledgeEntry("KB-03", "Location", "The workshop is next to the ferry terminal."),
)


def decision(category: str = "faq", language: str = "en") -> TriageDecision:
    return TriageDecision(category, language, 0.9, False, False, "test", tier="auto_answer")


def request(text: str = "When are you open on Saturday?", **kwargs: Any) -> HandlerRequest:
    return HandlerRequest(message=message(text), decision=decision(**kwargs), config=CONFIG)


@dataclass
class RecordingGenerator:
    reply: str = "We open at 9am on Saturdays."
    error: BaseException | None = None
    name: str = "recording"
    seen: list[GenerationRequest] = field(default_factory=list)

    def generate(self, request: GenerationRequest) -> str:
        self.seen.append(request)
        if self.error is not None:
            raise self.error
        return self.reply


class TestHandlerResult:
    def test_reply_and_hand_off_constructors(self) -> None:
        reply = HandlerResult.reply("t", "hello", sources=(Source("KB-1", "Hours", 1.0),))
        assert reply.outcome == "reply"
        assert "hello" not in repr(reply)
        hand_off = HandlerResult.hand_off("t", "nothing relevant")
        assert hand_off.outcome == "hand_off"
        assert hand_off.text == ""

    def test_a_reply_needs_text_and_a_hand_off_needs_a_reason(self) -> None:
        with pytest.raises(ValueError, match="text"):
            HandlerResult.reply("t", "  ")
        with pytest.raises(ValueError, match="reason"):
            HandlerResult.hand_off("t", "")

    def test_reasons_are_bounded_and_tags_are_identifiers(self) -> None:
        with pytest.raises(ValueError, match="reason"):
            HandlerResult.hand_off("t", "x" * 121)
        with pytest.raises(ValueError, match="tag"):
            HandlerResult.reply("t", "hi", tags=("tool: looked up order for a person",))
        assert HandlerResult.reply("t", "hi", tags=("tool:order_lookup",)).tags == (
            "tool:order_lookup",
        )

    def test_an_unknown_outcome_is_refused(self) -> None:
        with pytest.raises(ValueError, match="outcome"):
            HandlerResult(outcome="maybe", kind="t", reason="x")  # type: ignore[arg-type]


class TestRegistry:
    def test_a_category_gets_its_handler_and_everything_else_hands_off(self) -> None:
        template = Template({"en": "Book online."})
        registry = HandlerRegistry({"faq": template})
        assert registry.for_category("faq") is template
        assert isinstance(registry.for_category("booking"), HandOff)

    def test_a_custom_default(self) -> None:
        default = HandOff(reason="maintenance")
        assert HandlerRegistry({}, default=default).for_category("faq") is default

    def test_validate_refuses_an_unknown_category(self) -> None:
        with pytest.raises(ConfigError, match="'cakes'"):
            HandlerRegistry({"cakes": HandOff()}).validate(CONFIG)

    def test_validate_refuses_a_handler_that_could_never_run(self) -> None:
        with pytest.raises(ConfigError, match="never be auto-answered"):
            HandlerRegistry({"refund": Template({"en": "x"})}).validate(CONFIG)

    def test_validate_accepts_a_good_registry(self) -> None:
        HandlerRegistry({"faq": HandOff()}).validate(CONFIG)

    def test_built_ins_satisfy_the_protocol(self) -> None:
        for handler in (HandOff(), Template({"en": "x"}), grounded()):
            assert isinstance(handler, Handler)


class TestHandOff:
    def test_always_hands_off_with_its_reason(self) -> None:
        result = HandOff(reason="answered by a person this month").handle(request())
        assert result == HandlerResult.hand_off(
            "hand_off", "answered by a person this month", code="no_handler"
        )


class TestTemplate:
    def test_chooses_the_text_for_the_message_language(self) -> None:
        template = Template({"en": "Join online.", "es": "Únete en línea."}, name="membership")
        result = template.handle(request(language="es"))
        assert result == HandlerResult.reply("membership", "Únete en línea.")

    def test_hands_off_rather_than_answering_in_the_wrong_language(self) -> None:
        result = Template({"en": "Join online."}).handle(request(language="es"))
        assert result.outcome == "hand_off"
        assert result.reason == "no template text for language es"

    def test_needs_at_least_one_non_empty_text(self) -> None:
        with pytest.raises(ValueError, match="text"):
            Template({})
        with pytest.raises(ValueError, match="text"):
            Template({"en": " "})

    def test_validate_against_config_languages(self) -> None:
        with pytest.raises(ConfigError, match="'fr'"):
            Template({"fr": "Bonjour"}).validate(CONFIG)
        Template({"en": "x"}).validate(CONFIG)

    def test_from_config(self) -> None:
        config = bike_config()
        config = type(config)(
            organisation=config.organisation,
            triage=config.triage,
            templates={"membership": {"en": "Join online."}},
        )
        assert Template.from_config(config, "membership").handle(request()).text == "Join online."
        with pytest.raises(ConfigError, match="no template named 'missing'"):
            Template.from_config(config, "missing")


def grounded(generator: Any = None, **kwargs: Any) -> GroundedAnswer:
    return GroundedAnswer(
        InMemoryRetriever(ENTRIES),
        generator if generator is not None else RecordingGenerator(),
        min_score=kwargs.pop("min_score", 0.5),
        **kwargs,
    )


class TestGroundedAnswer:
    def test_answers_from_retrieved_passages_and_returns_its_sources(self) -> None:
        generator = RecordingGenerator()
        result = grounded(generator).handle(request("What are your opening hours on Saturday?"))
        assert result.outcome == "reply"
        assert result.kind == "grounded_answer"
        assert result.text == "We open at 9am on Saturdays."
        assert [source.id for source in result.sources] == ["KB-01"]
        sent = generator.seen[0]
        assert [passage.entry.id for passage in sent.passages] == ["KB-01"]
        assert sent.language == "en"
        assert sent.language_name == "English"
        assert "Example Bike Workshop" in sent.instructions

    def test_the_generator_is_told_the_messages_channel_and_inbox(self) -> None:
        generator = RecordingGenerator()
        incoming = dataclasses.replace(
            message("What are your opening hours on Saturday?"),
            channel_kind="instagram",
            inbox="7",
        )
        grounded(generator).handle(HandlerRequest(incoming, decision(), CONFIG))
        assert (generator.seen[0].channel_kind, generator.seen[0].inbox) == ("instagram", "7")

    def test_refuses_when_nothing_scores_above_the_threshold(self) -> None:
        generator = RecordingGenerator()
        result = grounded(generator).handle(request("Do you sell pianos?"))
        assert result == HandlerResult.hand_off(
            "grounded_answer", "no knowledge entry scored at least 0.50", code="low_score"
        )
        assert generator.seen == []

    def test_refuses_when_the_generator_says_the_context_is_insufficient(self) -> None:
        generator = RecordingGenerator(reply=f"  {REFUSAL_SENTINEL} ")
        result = grounded(generator).handle(request("What are your opening hours?"))
        assert result.reason == "the generator found the context insufficient"

    def test_refuses_an_empty_generation(self) -> None:
        result = grounded(RecordingGenerator(reply="")).handle(request("opening hours"))
        assert result.outcome == "hand_off"

    def test_a_generator_failure_hands_off_with_its_type_only(self) -> None:
        generator = RecordingGenerator(error=TimeoutError("echo: opening hours please"))
        result = grounded(generator).handle(request("opening hours"))
        assert result.reason == "generator recording failed (TimeoutError)"

    def test_a_gateway_402_is_named_as_the_provider_being_out_of_credit(self) -> None:
        # INC-117: OpenRouter's 402 reached the hand-off note as APIConnectionError only.
        class APIConnectionError(Exception):
            pass

        body = '{"error": {"message": "Insufficient credits. Add more using ...", "code": 402}}'
        generator = RecordingGenerator(error=APIConnectionError(f"OpenrouterException - {body}"))
        result = grounded(generator).handle(request("opening hours"))
        assert result.reason == (
            "generator recording failed: the model provider is out of credit (APIConnectionError)"
        )

    def test_a_connection_error_that_is_not_a_402_keeps_the_type_only_note(self) -> None:
        class APIConnectionError(Exception):
            pass

        generator = RecordingGenerator(error=APIConnectionError("Connection refused"))
        result = grounded(generator).handle(request("opening hours"))
        assert result.reason == "generator recording failed (APIConnectionError)"

    def test_a_retriever_failure_hands_off(self) -> None:
        class Broken:
            def search(self, query: str, *, limit: int) -> list[Passage]:
                raise OSError("index missing")

        result = GroundedAnswer(Broken(), RecordingGenerator(), min_score=0.1).handle(request())
        assert result.reason == "retrieval failed (OSError)"

    def test_the_reply_text_never_names_its_sources(self) -> None:
        result = grounded().handle(request("opening hours on Saturday"))
        assert [(s.id, s.title) for s in result.sources] == [("KB-01", "Opening hours")]
        assert "Source" not in result.text
        assert "KB-01" not in result.text

    def test_there_is_no_option_to_cite_in_the_text(self) -> None:
        with pytest.raises(TypeError):
            grounded(cite=True)

    def test_a_source_carries_its_entry_public_url(self) -> None:
        linked = KnowledgeEntry(
            "KB-09",
            "Returns",
            "Returns are free within 30 days.",
            url="https://bikes.example/returns",
        )
        result = GroundedAnswer(
            InMemoryRetriever((linked,)), ExtractiveGenerator(), min_score=0.1, limit=1
        ).handle(request("returns"))
        # "returns" is the entry's title, so it is also a phrase match.
        assert result.sources == (
            Source(
                "KB-09",
                "Returns",
                result.sources[0].score,
                "https://bikes.example/returns",
                phrase_match=True,
            ),
        )
        assert "https://" not in result.text

    def test_a_source_without_a_public_url_has_none(self) -> None:
        result = grounded().handle(request("opening hours on Saturday"))
        assert [s.url for s in result.sources] == [None]

    def test_spanish_keywords_find_an_english_entry(self) -> None:
        result = grounded().handle(request("Tengo un pinchazo en la rueda", language="es"))
        assert [source.id for source in result.sources] == ["KB-02"]

    def test_limit_and_threshold_must_be_sensible(self) -> None:
        with pytest.raises(ValueError, match="limit"):
            grounded(limit=0)
        with pytest.raises(ValueError, match="min_score"):
            grounded(min_score=-1)


class TestRetrievedEntries:
    """Every entry retrieval returned, used or not, for the audit record's trace."""

    def test_a_reply_records_every_entry_retrieved_and_which_were_used(self) -> None:
        result = grounded(min_score=0.5).handle(request("opening hours on Saturday"))
        assert result.retrieved
        assert result.retrieved[0] == Retrieved("KB-01", result.retrieved[0].score, used=True)
        assert all(r.used == (r.score >= 0.5) for r in result.retrieved)
        assert [r.id for r in result.retrieved if r.used] == [s.id for s in result.sources]

    def test_a_refusal_below_the_minimum_score_keeps_the_near_misses(self) -> None:
        result = grounded(min_score=50).handle(request("opening hours on Saturday"))
        assert result.outcome == "hand_off"
        assert [r.id for r in result.retrieved][:1] == ["KB-01"]
        assert not any(r.used for r in result.retrieved)

    def test_a_generator_refusal_keeps_what_was_retrieved(self) -> None:
        generator = RecordingGenerator(reply=REFUSAL_SENTINEL)
        result = grounded(generator).handle(request("opening hours on Saturday"))
        assert result.reason == "the generator found the context insufficient"
        assert [r.id for r in result.retrieved if r.used] == ["KB-01"]

    def test_answering_from_the_whole_knowledge_uses_only_the_entries_cited(self) -> None:
        # Every entry is given to the generator, so "used" means the answer cited it.
        config = dataclasses.replace(CONFIG, knowledge=KnowledgePolicy(answering="whole"))
        generator = RecordingGenerator(reply="We fix flat tyres while you wait.\nSOURCES: [KB-02]")
        handler = GroundedAnswer.whole_knowledge(config, ENTRIES, generator)
        result = handler.handle(HandlerRequest(message("Can you fix a flat?"), decision(), config))
        assert result.outcome == "reply"
        assert {r.id: r.used for r in result.retrieved} == {
            "KB-01": False,
            "KB-02": True,
            "KB-03": False,
        }

    def test_answering_from_the_whole_knowledge_citing_nothing_uses_nothing(self) -> None:
        config = dataclasses.replace(CONFIG, knowledge=KnowledgePolicy(answering="whole"))
        generator = RecordingGenerator(reply="We fix flat tyres while you wait.")
        handler = GroundedAnswer.whole_knowledge(config, ENTRIES, generator)
        result = handler.handle(HandlerRequest(message("Can you fix a flat?"), decision(), config))
        assert result.reason == "the answer cited no knowledge entry"
        assert [r.id for r in result.retrieved] == ["KB-01", "KB-02", "KB-03"]
        assert not any(r.used for r in result.retrieved)

    def test_scores_are_rounded_and_only_ids_are_kept(self) -> None:
        result = grounded().handle(request("opening hours on Saturday"))
        for entry in result.retrieved:
            assert entry.score == round(entry.score, 4)
            assert "Tuesday" not in repr(entry)
            assert "Opening hours" not in repr(entry)

    def test_retrieved_entries_do_not_change_what_a_result_equals(self) -> None:
        result = grounded(min_score=50).handle(request("opening hours on Saturday"))
        assert result == HandlerResult.hand_off(
            "grounded_answer", "no knowledge entry scored at least 50.00", code="low_score"
        )

    def test_a_retriever_failure_retrieved_nothing(self) -> None:
        class Broken:
            def search(self, query: str, *, limit: int) -> list[Passage]:
                raise OSError("index missing")

        result = GroundedAnswer(Broken(), RecordingGenerator(), min_score=0.1).handle(request())
        assert result.retrieved == ()

    def test_the_constructors_take_retrieved_entries(self) -> None:
        found = (Retrieved("KB-01", 2.5, used=False),)
        assert HandlerResult.hand_off("x", "why", retrieved=found).retrieved == found
        assert HandlerResult.reply("x", "text", retrieved=found).retrieved == found


NAMED_ENTRIES = (
    KnowledgeEntry(
        "NAMED-01",
        "Contact Example Bike Workshop",
        "Write to Example Bike Workshop through this chat.",
    ),
    KnowledgeEntry(
        "NAMED-02",
        "Example Bike Workshop opening hours",
        "Example Bike Workshop is open Tuesday to Saturday.",
    ),
    KnowledgeEntry(
        "NAMED-03",
        "What does Example Bike Workshop do?",
        "Example Bike Workshop is a made-up bicycle repair workshop run by volunteers.",
    ),
    KnowledgeEntry(
        "NAMED-04",
        "Flat tyres at Example Bike Workshop",
        "Example Bike Workshop fixes flat tyres while you wait.",
    ),
)
"""A knowledge base that names the organisation in every entry, as a real one does."""


class TestAQuestionAboutTheOrganisation:
    """Its name is in every entry, so it says nothing about which entry answers."""

    def handler(self, generator: RecordingGenerator | None = None) -> GroundedAnswer:
        return GroundedAnswer(
            InMemoryRetriever(NAMED_ENTRIES), generator or RecordingGenerator(), min_score=1.0
        )

    def test_the_name_alone_scores_too_low_to_answer_from(self) -> None:
        # Why the handler needs to know: plain retrieval finds nothing good.
        best = InMemoryRetriever(NAMED_ENTRIES).search("What is Example Bike Workshop?", limit=1)
        assert best[0].score < 1.0

    @pytest.mark.parametrize(
        ("text", "language"),
        [
            ("What is Example Bike Workshop?", "en"),
            ("what is example bike workshop", "en"),
            ("Tell me about Example Bike Workshop", "en"),
            ("What does Example Bike Workshop do?", "en"),
            ("Who are you?", "en"),
            ("Hi, what exactly does Example Bike Workshop do?", "en"),
            ("¿Qué es Example Bike Workshop?", "es"),
        ],
    )
    def test_is_answered_from_the_entry_that_says_what_it_is(
        self, text: str, language: str
    ) -> None:
        generator = RecordingGenerator(reply="We are a volunteer bicycle workshop.")
        result = self.handler(generator).handle(request(text, language=language))
        assert result.outcome == "reply", result.reason
        assert result.sources[0].id == "NAMED-03"
        # The model is still asked the visitor's own question.
        assert generator.seen[0].question == text

    def test_a_question_with_a_subject_is_retrieved_as_written(self) -> None:
        result = self.handler().handle(request("Does Example Bike Workshop fix flat tyres?"))
        assert result.sources[0].id == "NAMED-04"

    @pytest.mark.parametrize("text", ["hello?", "are you online", "?", "Hi, thanks!"])
    def test_a_greeting_is_not_a_question_about_the_organisation(self, text: str) -> None:
        result = self.handler().handle(request(text))
        assert result.outcome == "hand_off"


class TestExtractiveGenerator:
    def test_returns_the_top_passage_verbatim(self) -> None:
        passages = (Passage(ENTRIES[0], 2.0), Passage(ENTRIES[1], 1.0))
        text = ExtractiveGenerator().generate(
            GenerationRequest("q", "", passages, "en", "English", "rules")
        )
        assert text == ENTRIES[0].text

    def test_refuses_with_no_passages(self) -> None:
        text = ExtractiveGenerator().generate(GenerationRequest("q", "", (), "en", "English", ""))
        assert text == REFUSAL_SENTINEL


class TestInMemoryRetriever:
    def test_ranks_by_relevance_and_respects_the_limit(self) -> None:
        hits = InMemoryRetriever(ENTRIES).search("flat tyre repair while I wait", limit=2)
        assert hits[0].entry.id == "KB-02"
        assert len(hits) <= 2
        assert all(isinstance(hit, Passage) for hit in hits)
        assert isinstance(InMemoryRetriever(ENTRIES), Retriever)

    def test_irrelevant_queries_score_zero_and_are_not_returned(self) -> None:
        assert InMemoryRetriever(ENTRIES).search("piano lessons", limit=3) == []

    def test_an_empty_corpus_returns_nothing(self) -> None:
        assert InMemoryRetriever(()).search("anything", limit=3) == []

    def test_duplicate_ids_are_refused(self) -> None:
        with pytest.raises(ValueError, match="KB-01"):
            InMemoryRetriever((ENTRIES[0], ENTRIES[0]))

    def test_deterministic_tie_break(self) -> None:
        twins = (KnowledgeEntry("B", "same", "words"), KnowledgeEntry("A", "same", "words"))
        assert [hit.entry.id for hit in InMemoryRetriever(twins).search("same", limit=2)] == [
            "B",
            "A",
        ]


class TestMarkdownKnowledge:
    def test_loads_sections_with_ids_titles_and_keywords(self, tmp_path: Path) -> None:
        path = tmp_path / "kb.md"
        path.write_text(
            "# Example knowledge\n\nIntro text is ignored.\n\n"
            "## KB-01 Opening hours\nKeywords: horario, abierto\nOpen 9 to 6.\n\n"
            "## KB-02 Location\nNext to the ferry.\n",
            encoding="utf-8",
        )
        entries = load_markdown_knowledge(path)
        assert entries == (
            KnowledgeEntry("KB-01", "Opening hours", "Open 9 to 6.", ("horario", "abierto")),
            KnowledgeEntry("KB-02", "Location", "Next to the ferry."),
        )
        assert "Open 9" not in repr(entries[0])

    def test_an_entry_may_name_its_public_page(self, tmp_path: Path) -> None:
        path = tmp_path / "kb.md"
        path.write_text(
            "## KB-01 Opening hours\nKeywords: horario\nURL: https://bikes.example/hours\n"
            "Open 9 to 6.\n\n"
            "## KB-02 Location\nurl:  https://bikes.example/find-us?from=kb#map \n"
            "Keywords: ferry\nNext to the ferry.\n\n"
            "## KB-03 Repairs\nWe fix bikes.\n",
            encoding="utf-8",
        )
        entries = load_markdown_knowledge(path)
        assert [(e.id, e.url, e.keywords, e.text) for e in entries] == [
            ("KB-01", "https://bikes.example/hours", ("horario",), "Open 9 to 6."),
            (
                "KB-02",
                "https://bikes.example/find-us?from=kb#map",
                ("ferry",),
                "Next to the ferry.",
            ),
            ("KB-03", None, (), "We fix bikes."),
        ]

    @pytest.mark.parametrize(
        "url",
        [
            "http://bikes.example/hours",
            "/hours",
            "bikes.example/hours",
            "https://",
            "https:///hours",
            "ftp://bikes.example/hours",
            "javascript:alert(1)",
            "https://user:secret@bikes.example/hours",
            "https://bikes example/hours",
            "https://bikes.example/" + "a" * 2100,
            "",
        ],
    )
    def test_a_public_url_must_be_an_absolute_https_url(self, tmp_path: Path, url: str) -> None:
        path = tmp_path / "kb.md"
        path.write_text(f"## KB-01 Opening hours\nURL: {url}\nOpen 9 to 6.\n", encoding="utf-8")
        with pytest.raises(ValueError, match=r"KB-01.*absolute https URL"):
            load_markdown_knowledge(path)
        with pytest.raises(ValueError, match="absolute https URL"):
            KnowledgeEntry("KB-01", "Opening hours", "Open 9 to 6.", url=url)

    @pytest.mark.parametrize(
        ("body", "problem"),
        [
            ("## KB-01 Hours\nA\n## KB-01 Again\nB\n", "duplicate"),
            ("## KB-01\nNo title\n", "title"),
            ("## KB-01 Hours\n\n", "empty"),
            ("# nothing here\n", "no entries"),
        ],
    )
    def test_refuses_malformed_files(self, tmp_path: Path, body: str, problem: str) -> None:
        path = tmp_path / "kb.md"
        path.write_text(body, encoding="utf-8")
        with pytest.raises(ValueError, match=problem):
            load_markdown_knowledge(path)


class TestAnswerInstructions:
    def test_rendered_for_the_organisation_and_language(self) -> None:
        text = render_answer_instructions(CONFIG, "es")
        assert "Example Bike Workshop" in text
        assert "reply in Spanish" in text
        assert REFUSAL_SENTINEL in text

    def test_an_unsupported_language_replies_in_the_default(self) -> None:
        assert "reply in English" in render_answer_instructions(CONFIG, "other")


@dataclass
class FakeCompletion:
    content: str | None = "Open 9 to 6."
    error: BaseException | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)

    def __call__(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return {"choices": [{"message": {"content": self.content}}]}


class TestLiteLLMGenerator:
    def generation(self) -> GenerationRequest:
        return GenerationRequest(
            question="When do you open?",
            subject="Hours",
            passages=(Passage(ENTRIES[0], 1.5),),
            language="en",
            language_name="English",
            instructions="RULES",
        )

    def test_sends_instructions_context_and_question(self) -> None:
        fake = FakeCompletion()
        generator = LiteLLMGenerator(
            model="gemini/x", completion=fake, api_base="http://gw.example"
        )
        assert generator.generate(self.generation()) == "Open 9 to 6."
        assert generator.name == "litellm:gemini/x"
        call = fake.calls[0]
        system, user = call["messages"]
        assert system["content"].startswith("RULES")
        assert "[KB-01] Opening hours" in system["content"]
        assert user["content"] == "Subject: Hours\n\nWhen do you open?"
        assert call["api_base"] == "http://gw.example"
        assert call["temperature"] == 0

    def test_temperature_is_left_out_for_a_model_that_rejects_it(self) -> None:
        fake = FakeCompletion()
        generator = LiteLLMGenerator(
            model="gemini/no-temp", completion=fake, supports_temperature=lambda _: False
        )
        generator.generate(self.generation())
        assert "temperature" not in fake.calls[0]

    def test_the_spend_purpose_follows_the_request(self) -> None:
        # Intent: a draft a person asks for is billed under its own purpose.
        fake = FakeCompletion()
        generator = LiteLLMGenerator(model="litellm_proxy/x", completion=fake)
        generator.generate(self.generation())
        generator.generate(dataclasses.replace(self.generation(), purpose="draft"))
        tags = [str({k: v for k, v in call.items() if k != "messages"}) for call in fake.calls]
        assert "purpose:answer" in tags[0]
        assert "purpose:draft" in tags[1]

    def test_no_content_reads_as_a_refusal(self) -> None:
        generator = LiteLLMGenerator(completion=FakeCompletion(content=None))
        assert generator.generate(self.generation()) == REFUSAL_SENTINEL

    def test_without_litellm_explains_the_extra(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import sys

        monkeypatch.setitem(sys.modules, "litellm", None)
        with pytest.raises(ImportError, match=r"inbox-core\[litellm\]"):
            LiteLLMGenerator()

    def test_object_responses_and_api_key(self) -> None:
        ns = types.SimpleNamespace
        calls: list[dict[str, Any]] = []

        def completion(**kwargs: Any) -> Any:
            calls.append(kwargs)
            return ns(choices=[ns(message=ns(content="ok"))])

        assert LiteLLMGenerator(completion=completion, api_key="k").generate(self.generation())
        assert calls[0]["api_key"] == "k"

    def test_a_gateway_call_is_tagged_with_its_client_channel_inbox_and_purpose(self) -> None:
        fake = FakeCompletion()
        generation = dataclasses.replace(self.generation(), channel_kind="email", inbox="4")
        generator = LiteLLMGenerator(
            model="litellm_proxy/assistant", completion=fake, client_id="example-bike-workshop"
        )
        generator.generate(generation)
        assert fake.calls[0]["extra_body"] == {
            "metadata": {
                "tags": [
                    "client:example-bike-workshop",
                    "channel:email",
                    "inbox:4",
                    "purpose:answer",
                ]
            }
        }

    def test_a_call_straight_to_a_provider_carries_no_tags(self) -> None:
        fake = FakeCompletion()
        LiteLLMGenerator(model="gemini/x", completion=fake, client_id="c").generate(
            self.generation()
        )
        assert "extra_body" not in fake.calls[0]


def test_a_generation_without_a_subject_sends_the_question_alone() -> None:
    fake = FakeCompletion()
    generation = GenerationRequest("When?", "", (Passage(ENTRIES[0], 1.0),), "en", "English", "R")
    LiteLLMGenerator(completion=fake).generate(generation)
    assert fake.calls[0]["messages"][1]["content"] == "When?"


HAND_WRITTEN = """\
## KB-20 Volunteering
Keywords: volunteer, coordinator
To volunteer, email our coordinator at jane.doe@mail.example.

## KB-21 Contacting us
Keywords: contact, email, write
Write to the workshop at Hello@Bikes.example.

## KB-22 Calling the coordinator
Keywords: call, phone, ring
Ring our coordinator on +1 415 555 2671.

## KB-23 Calling the workshop
Keywords: telephone, workshop line
The workshop line is (212) 555-0123.
"""


class TestContactDetailsInAnAnswer:
    """The owner's rule: a reply may give only contact details ``knowledge.allow`` lists.

    The knowledge here is written by hand and loaded directly, so the sync's
    gate never saw it; the extractive generator copies an entry verbatim, as a
    model that copies a personal address into its reply would.
    """

    @pytest.fixture
    def answerer(self, tmp_path: Path) -> GroundedAnswer:
        path = tmp_path / "knowledge.md"
        path.write_text(HAND_WRITTEN, encoding="utf-8")
        retriever = InMemoryRetriever(load_markdown_knowledge(path))
        return GroundedAnswer(retriever, ExtractiveGenerator(), min_score=0.1, limit=1)

    @staticmethod
    def ask(answerer: GroundedAnswer, text: str, allow: tuple[str, ...]) -> HandlerResult:
        config = dataclasses.replace(CONFIG, knowledge=KnowledgePolicy(allow=allow))
        return answerer.handle(HandlerRequest(message(text), decision(), config))

    ALLOW = ("hello@bikes.example", "+1 212-555-0123")

    def test_a_personal_email_address_is_handed_to_a_person(self, answerer: GroundedAnswer) -> None:
        result = self.ask(answerer, "How do I volunteer?", self.ALLOW)
        assert result.outcome == "hand_off"
        assert result.reason == "the answer gives an unlisted email address"
        assert "jane" not in result.reason

    def test_the_listed_address_is_sent_whatever_its_case(self, answerer: GroundedAnswer) -> None:
        result = self.ask(answerer, "Can I email you? How do I contact you?", self.ALLOW)
        assert result.outcome == "reply"
        assert "Hello@Bikes.example" in result.text

    def test_a_personal_phone_number_is_handed_to_a_person(self, answerer: GroundedAnswer) -> None:
        result = self.ask(answerer, "Can I call or phone someone?", self.ALLOW)
        assert result.reason == "the answer gives an unlisted phone number"

    def test_the_listed_number_is_sent_in_another_format(self, answerer: GroundedAnswer) -> None:
        result = self.ask(answerer, "What is the workshop telephone line?", self.ALLOW)
        assert result.outcome == "reply"
        assert "(212) 555-0123" in result.text

    def test_with_nothing_allowed_no_address_is_sent(self, answerer: GroundedAnswer) -> None:
        result = self.ask(answerer, "Can I email you? How do I contact you?", ())
        assert result.reason == "the answer gives an unlisted email address"


class TestKnowledgeThatChangesWhileAnswering:
    """INC-134, part learned-answers-store: a message in flight keeps its knowledge."""

    def test_one_message_searches_one_fixed_view_whatever_the_live_knowledge_does(self) -> None:
        class Changing:
            """A retriever whose knowledge moves on as soon as a message has pinned it."""

            def __init__(self) -> None:
                self.fixed = InMemoryRetriever(ENTRIES)
                self.live = InMemoryRetriever(
                    (*ENTRIES, KnowledgeEntry("A-1", "Flat tyre repair", "Approved: ten minutes."))
                )
                self.pinned_calls = 0

            def pinned(self) -> Retriever:
                self.pinned_calls += 1
                return self.fixed

            def search(self, query: str, *, limit: int) -> list[Passage]:
                return self.live.search(query, limit=limit)

        changing = Changing()
        handler = GroundedAnswer(changing, ExtractiveGenerator(), min_score=0.1, limit=1)

        result = handler.handle(request("Can you fix a flat tyre?"))

        assert isinstance(result, HandlerResult)
        assert [s.id for s in result.sources] == ["KB-02"]
        assert changing.pinned_calls == 1
