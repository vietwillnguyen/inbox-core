"""Handlers: the pluggable step that decides what to say to a message.

The pipeline calls a handler only for a message whose tier is ``auto_answer``,
choosing it by category from a :class:`HandlerRegistry`. A handler returns a
:class:`HandlerResult`: a reply to deliver, or a hand-off to a person. It never
sends anything itself and never chooses a tier; delivery and escalation stay in
the pipeline, so every handler inherits the same modes, gates and caps.

Three built-ins:

- :class:`GroundedAnswer` answers from retrieved knowledge entries, or from the
  whole knowledge base (:meth:`GroundedAnswer.whole_knowledge`), and returns
  the sources it used, refusing when nothing scores above its threshold. The
  sources travel beside the text, never in it: the pipeline keeps them for
  staff, and when the client opts in (``delivery.show_sources``) adds a line
  linking to the public pages of the ones that have one, never an id or title.
- :class:`Template` returns fixed text the client wrote, chosen by language.
- :class:`HandOff` always hands off.

How later handler kinds fit without changing this protocol is described in
``docs/design.md`` ("Handlers").
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from types import MappingProxyType
from typing import Literal, Protocol, runtime_checkable

from inbox_core.acceptance import states_acceptance
from inbox_core.config import ClientConfig, ConfigError
from inbox_core.knowledge import (
    WHOLE_LIMIT,
    KnowledgeEntry,
    Passage,
    Retriever,
    WholeKnowledge,
    is_about_organisation,
)
from inbox_core.knowledge.gate import unlisted_contacts
from inbox_core.messages import HistoryTurn, IncomingMessage
from inbox_core.prompts import REFUSAL_SENTINEL, render_answer_instructions
from inbox_core.triage import TriageDecision

__all__ = [
    "HANDOFF_CODES",
    "MISSING_KNOWLEDGE_CODES",
    "ExtractiveGenerator",
    "GenerationRequest",
    "Generator",
    "GroundedAnswer",
    "HandOff",
    "Handler",
    "HandlerRegistry",
    "HandlerRequest",
    "HandlerResult",
    "Outcome",
    "Retrieved",
    "Source",
    "Template",
    "take_citations",
]

logger = logging.getLogger("inbox_core.handlers")

Outcome = Literal["reply", "hand_off"]
"""What a handler decided: deliver this text, or give the message to a person."""

MAX_REASON = 120

HANDOFF_CODES = (
    "low_score",
    "context_insufficient",
    "nothing_cited",
    "retrieval_failed",
    "generator_failed",
    "unlisted_contact",
    "states_acceptance",
    "no_template",
    "no_handler",
)
"""Why a handler handed a message off, as a fixed code the core can read.

``reason`` is a phrase for people; this is the same fact for code, so a rule
such as "learn from a person's reply" never reads a phrase.
"""

MISSING_KNOWLEDGE_CODES = frozenset({"low_score", "context_insufficient", "nothing_cited"})
"""The codes that mean the knowledge lacked the answer: nothing scored, the model said the
context was insufficient, or its answer cited no entry. A hand-off for any other code is
not a gap in the knowledge, so no reply to it teaches the assistant anything."""
_EXPIRED_SLACK = 10


def _pinned(retriever: Retriever) -> Retriever:
    """The retriever as it is now, fixed, when it changes while the service runs."""
    pin = getattr(retriever, "pinned", None)
    return pin() if callable(pin) else retriever


_TAG = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,63}$")


@dataclass(frozen=True)
class Source:
    """A knowledge entry a reply was grounded in, recorded by id and title.

    ``url`` is the entry's public page, when it has one. The id and title are
    for staff; the url is the only part the public may be shown, and only
    when the client sets ``delivery.show_sources``.

    ``passage`` is the title and text the reply was written from. The
    pipeline's published-price check (:mod:`inbox_core.prices`) reads it; it
    is never stored, audited or shown. A handler that leaves it empty cites
    no price, so any price in its reply is unstated.

    ``phrase_match`` says the question was exactly the entry's title or one of
    its keywords (:attr:`inbox_core.knowledge.Passage.phrase_match`), which is
    why it was used even if ``score`` is below the minimum.
    """

    id: str
    title: str
    score: float
    url: str | None = None
    passage: str = field(default="", repr=False, compare=False)
    phrase_match: bool = False


@dataclass(frozen=True)
class Retrieved:
    """A knowledge entry retrieval returned for a message, whether or not it was used.

    For the audit record, so a live answer or refusal can be traced: the
    entry's id, its score, and whether it was ``used``. Answering from
    retrieved passages, an entry is used when it was given to the generator:
    it cleared the handler's minimum score or was a phrase match, was current,
    and was within the handler's limit. Answering from the whole knowledge,
    every entry is given to the generator, so an entry is used only when the
    answer cites it. Ids only, like the audit record's ``sources``: never the
    entry's title or text, which a reader looks up in the knowledge file.
    """

    id: str
    score: float
    used: bool


@dataclass(frozen=True)
class HandlerRequest:
    """Everything a handler is given about one message.

    One object rather than positional arguments so that the core can add
    context later (the conversation so far, a tool budget) as new fields with
    defaults, and existing handlers keep working unchanged.
    """

    message: IncomingMessage
    decision: TriageDecision
    config: ClientConfig
    purpose: str = "answer"
    """The spend purpose of the model call, ``answer`` unless a person asked for a draft."""


@dataclass(frozen=True)
class HandlerResult:
    """What a handler decided.

    ``kind`` names the handler, for the audit record and per-path metrics.
    ``reason`` says why a hand-off happened, as a short fixed phrase.
    ``requires_approval`` makes delivery hold the reply for a person whatever
    the mode, which is how a handler that proposes an action asks for sign-off.
    ``tags`` are identifiers for the audit record, such as ``tool:order_lookup``;
    the pattern they must match cannot carry free text.
    ``retrieved`` is every entry a retrieving handler looked at, used or not,
    for the audit record's trace; it is diagnostic and never part of what two
    results compare equal on.
    ``sign_off`` is one line the pipeline adds after ``text``, and before any
    public links, as the reply's sign-off; the reply checks read it with the
    text. :class:`GroundedAnswer` sets it from the client's voice
    (``voice.sign_off``); it is empty otherwise. ``code`` is a hand-off's
    reason as one of :data:`HANDOFF_CODES`, or empty when a handler gives none.
    """

    outcome: Outcome
    kind: str
    text: str = field(default="", repr=False)
    sources: tuple[Source, ...] = ()
    reason: str = ""
    requires_approval: bool = False
    tags: tuple[str, ...] = ()
    retrieved: tuple[Retrieved, ...] = field(default=(), compare=False)
    sign_off: str = field(default="", repr=False)
    code: str = ""

    def __post_init__(self) -> None:
        if self.outcome not in ("reply", "hand_off"):
            raise ValueError("outcome must be 'reply' or 'hand_off'")
        if "\n" in self.sign_off or "\r" in self.sign_off:
            raise ValueError("sign_off must be one line")
        if self.outcome == "reply" and not self.text.strip():
            raise ValueError("a reply needs non-empty text")
        if self.outcome == "hand_off" and not self.reason:
            raise ValueError("a hand-off needs a reason")
        if len(self.reason) > MAX_REASON:
            raise ValueError(f"reason must be at most {MAX_REASON} characters")
        if self.code and self.code not in HANDOFF_CODES:
            raise ValueError("code must be one of the hand-off codes")
        for tag in self.tags:
            if not _TAG.match(tag):
                raise ValueError(f"tag {tag!r} must be a lower-case identifier")

    @classmethod
    def reply(
        cls,
        kind: str,
        text: str,
        *,
        sources: tuple[Source, ...] = (),
        requires_approval: bool = False,
        tags: tuple[str, ...] = (),
        retrieved: tuple[Retrieved, ...] = (),
        sign_off: str = "",
    ) -> HandlerResult:
        """A reply to deliver."""
        return cls(
            "reply",
            kind,
            text=text,
            sources=sources,
            requires_approval=requires_approval,
            tags=tags,
            retrieved=retrieved,
            sign_off=sign_off,
        )

    @property
    def signed_text(self) -> str:
        """``text`` with ``sign_off`` on a line of its own after a blank line, if there is one."""
        return f"{self.text}\n\n{self.sign_off}" if self.sign_off else self.text

    @classmethod
    def hand_off(
        cls,
        kind: str,
        reason: str,
        *,
        tags: tuple[str, ...] = (),
        retrieved: tuple[Retrieved, ...] = (),
        code: str = "",
    ) -> HandlerResult:
        """Give the message to a person, for ``reason``, which ``code`` names."""
        return cls("hand_off", kind, reason=reason, tags=tags, retrieved=retrieved, code=code)


@runtime_checkable
class Handler(Protocol):
    """Decides what to say to one auto-answerable message."""

    @property
    def name(self) -> str:
        """A short identifier for audit records and logs."""
        ...

    def handle(self, request: HandlerRequest) -> HandlerResult:
        """A reply or a hand-off. May raise; the pipeline treats that as a hand-off."""
        ...


class HandOff:
    """Always hands off. The default for any category without a handler."""

    def __init__(self, *, reason: str = "no handler answers this category", name: str = "hand_off"):
        self.name = name
        self.reason = reason

    def handle(self, request: HandlerRequest) -> HandlerResult:
        """A hand-off with this handler's reason."""
        return HandlerResult.hand_off(self.name, self.reason, code="no_handler")


class Template:
    """Fixed text the client wrote, by language code.

    A message in a language the template has no text for is handed off rather
    than answered in the wrong language.
    """

    def __init__(self, texts: Mapping[str, str], *, name: str = "template") -> None:
        if not texts or any(not isinstance(t, str) or not t.strip() for t in texts.values()):
            raise ValueError("a template needs at least one non-empty text")
        self.name = name
        self.texts = MappingProxyType(dict(texts))

    @classmethod
    def from_config(cls, config: ClientConfig, template: str) -> Template:
        """The template named ``template`` in the client's configuration."""
        texts = config.templates.get(template)
        if texts is None:
            raise ConfigError([f"no template named {template!r} in the configuration"])
        return cls(texts, name=template)

    def validate(self, config: ClientConfig) -> None:
        """Raise :class:`ConfigError` if any text is for an unconfigured language."""
        unknown = sorted(set(self.texts) - set(config.triage.languages))
        if unknown:
            raise ConfigError(
                [
                    f"template {self.name!r} has text for unconfigured language {code!r}"
                    for code in unknown
                ]
            )

    def handle(self, request: HandlerRequest) -> HandlerResult:
        """The text for the message's language, or a hand-off."""
        language = request.decision.language
        text = self.texts.get(language)
        if text is None:
            return HandlerResult.hand_off(
                self.name, f"no template text for language {language}", code="no_template"
            )
        return HandlerResult.reply(self.name, text)


@dataclass(frozen=True)
class GenerationRequest:
    """What a generator is given: the question, the passages and the rules.

    ``channel_kind`` and ``inbox`` are the message's
    (:class:`inbox_core.messages.IncomingMessage`), so a generator behind a
    gateway can say which channel a call was for; empty when not known.
    ``history`` is the conversation so far, oldest first, for a generator to
    read as context only (:mod:`inbox_core.history`); empty when none was read.
    """

    question: str = field(repr=False)
    subject: str = field(repr=False)
    passages: tuple[Passage, ...]
    language: str
    language_name: str
    instructions: str = field(repr=False)
    channel_kind: str = ""
    inbox: str = ""
    history: tuple[HistoryTurn, ...] = field(default=(), repr=False)
    purpose: str = "answer"


@runtime_checkable
class Generator(Protocol):
    """Writes an answer from passages, or returns the refusal sentinel."""

    @property
    def name(self) -> str:
        """A short identifier for audit records and logs."""
        ...

    def generate(self, request: GenerationRequest) -> str:
        """The answer text, or :data:`inbox_core.prompts.REFUSAL_SENTINEL`."""
        ...


class ExtractiveGenerator:
    """Returns the best passage's text verbatim. Deterministic; for tests and demos."""

    name = "extractive"

    def generate(self, request: GenerationRequest) -> str:
        """The top passage's text, or the refusal sentinel when there is none."""
        if not request.passages:
            return REFUSAL_SENTINEL
        return request.passages[0].entry.text


_CITATION_LINE = re.compile(r"^\W*sources\W*:", re.IGNORECASE)
_CITATION_TAIL = re.compile(r"\bSOURCES\W*:")
_BRACKETED = re.compile(r"\[([^\[\]\s]{1,256})\]")
_INLINE = re.compile(r"[ \t]*\[([^\[\]\s]{1,256})\]")


def take_citations(text: str, passages: Sequence[Passage]) -> tuple[str, tuple[Passage, ...]]:
    """``text`` without its citations, and the passages they name, without repeats.

    A citation is a :data:`inbox_core.prompts.CITATION_MARKER` line (the
    marker in any case at the start of a line, or in capitals later in one,
    with the ids in square brackets or separated by commas) and any ``[id]``
    of a passage written in the reply itself, which is taken out too, so no id
    reaches the sender. An id that names no passage is ignored, and other
    bracketed text in the reply is left as it is.
    """
    by_id = {passage.entry.id: passage for passage in passages}
    named: list[str] = []

    def inline(match: re.Match[str]) -> str:
        if match.group(1) not in by_id:
            return match.group(0)
        named.append(match.group(1))
        return ""

    kept: list[str] = []
    for line in text.splitlines():
        start = 0 if _CITATION_LINE.match(line) else _last_start(_CITATION_TAIL, line)
        if start is not None:
            listed = line[start:].split(":", 1)[1]
            ids = _BRACKETED.findall(listed) or re.split(r"[\s,;]+", listed)
            named.extend(found.strip(" *_`.") for found in ids)
            line = line[:start]
        kept.append(_INLINE.sub(inline, line).rstrip())
    cited = tuple(by_id[i] for i in dict.fromkeys(named) if i in by_id)
    return "\n".join(kept).strip(), cited


def _last_start(pattern: re.Pattern[str], line: str) -> int | None:
    starts = [match.start() for match in pattern.finditer(line)]
    return starts[-1] if starts else None


def _generator_failure(name: str, exc: Exception) -> str:
    """The hand-off note for a failed generator: the type only, never the error's text.

    A provider out of credit answers 402, which LiteLLM reports as a connection
    error, so the type alone sends someone looking at the network. The adapter
    is imported here because it imports this module.
    """
    from inbox_core.adapters.litellm import is_billing_error
    from inbox_core.alerts import model_failure_kind

    if is_billing_error(exc):
        return (
            f"generator {name} failed: the model provider is out of credit ({type(exc).__name__})"
        )
    if model_failure_kind(exc) == "model_budget":
        return f"generator {name} failed: the daily model budget is used up ({type(exc).__name__})"
    return f"generator {name} failed ({type(exc).__name__})"


class GroundedAnswer:
    """Answers from the client's knowledge, and says which entries it used.

    A message that only asks what the organisation is ("What is <name>?",
    see :func:`inbox_core.knowledge.is_about_organisation`) is searched for
    with the organisation's name and summary from the client's configuration
    instead of its own words, which every entry shares.

    A passage is used when it scores at least ``min_score`` or is a phrase
    match (:attr:`inbox_core.knowledge.Passage.phrase_match`): a short
    question that is exactly an entry's title or keyword, such as "How can I
    volunteer?", names that entry even when its words are in every entry and
    so score low.

    Refuses (hands off) when no passage is used, when the generator returns
    the refusal sentinel or nothing, and when retrieval or generation fails,
    and when the answer holds an email address or phone number that
    ``knowledge.allow`` does not list. Only the passages used are given to
    the generator, and those are the sources returned,
    so ``limit`` should match what the generator actually uses (1 for
    :class:`ExtractiveGenerator`).
    A passage whose entry has expired (:attr:`KnowledgeEntry.expires` before
    today in the organisation's ``delivery.timezone``, by ``clock``) is never
    used, whichever retriever found it: an upcoming event stops being
    announced the day after it, even if the knowledge file was not synced.
    The reply text is the generator's alone; it never names its sources.
    The client's sign-off for the reply's language (``voice.sign_off``) is
    returned beside it, for the pipeline to add.

    With ``generator_picks_sources``, the generator is asked to name the passages it used
    (:func:`take_citations`), and only those are the sources returned, so the
    pipeline's price and payment checks hold the reply to them alone. A reply
    that cites none of the passages it was given is handed off.
    A reply that says someone is accepted, approved or has a place
    (:func:`inbox_core.acceptance.states_acceptance`) is handed off too.
    :meth:`whole_knowledge` builds this way of answering.
    """

    def __init__(
        self,
        retriever: Retriever,
        generator: Generator,
        *,
        min_score: float,
        limit: int = 3,
        name: str = "grounded_answer",
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        generator_picks_sources: bool = False,
    ) -> None:
        if limit < 1:
            raise ValueError("limit must be at least 1")
        if min_score < 0:
            raise ValueError("min_score must not be negative")
        self.name = name
        self._retriever = retriever
        self._generator = generator
        self._min_score = min_score
        self._limit = limit
        self._clock = clock
        self._picks = generator_picks_sources

    @classmethod
    def whole_knowledge(
        cls,
        config: ClientConfig,
        entries: Sequence[KnowledgeEntry],
        generator: Generator,
        *,
        name: str = "grounded_answer",
        live: Retriever | None = None,
    ) -> GroundedAnswer:
        """Answers from every entry, citing the ones it used (``knowledge.answering = "whole"``).

        Raises :class:`ConfigError` when the knowledge is over the client's
        ``knowledge.whole_max_tokens`` rather than send it whole with every
        message, when there is no knowledge to answer from, and for the
        :class:`ExtractiveGenerator`, which cannot tell which entry answers a
        question and would answer every one with the first.

        ``live`` is a retriever of every entry that follows knowledge changing while the service
        runs (:meth:`inbox_core.knowledge.live.LiveKnowledge.whole`); ``entries`` are then the
        knowledge now, checked against the size limit here, and the limit on each change is
        checked by whoever makes it.
        """
        if isinstance(generator, ExtractiveGenerator):
            raise ConfigError(
                ["knowledge.answering is 'whole', which the extractive stand-in cannot answer"]
            )
        whole = WholeKnowledge(entries)
        config.knowledge.check_whole_knowledge(whole.tokens)
        if not whole.entries:
            raise ConfigError(["knowledge.answering is 'whole', but the knowledge has no entries"])
        return cls(
            live or whole,
            generator,
            min_score=0.0,
            limit=len(whole.entries) if live is None else WHOLE_LIMIT,
            name=name,
            generator_picks_sources=True,
        )

    def _passages(
        self, retriever: Retriever, query: str, today: date
    ) -> tuple[Sequence[Passage], tuple[Passage, ...]]:
        """What ``retriever`` found for ``query``, and the current passages used from it."""
        found: Sequence[Passage] = retriever.search(query, limit=self._limit + _EXPIRED_SLACK)
        used = tuple(
            p
            for p in found
            if (p.score >= self._min_score or p.phrase_match or p.floored)
            and p.entry.is_current(today)
        )[: self._limit]
        return found, used

    def handle(self, request: HandlerRequest) -> HandlerResult:
        """A grounded reply with its sources, or a hand-off saying why not."""
        message = request.message
        query = f"{message.subject}\n{message.text}".strip()
        organisation = request.config.organisation
        if is_about_organisation(query, organisation.name):
            # Asked only what the organisation is: its name is in every entry
            # and matches none well, so search with what the client says the
            # organisation is. The generator still gets the visitor's question.
            query = f"{organisation.name}\n{organisation.summary}"
        today = self._clock().astimezone(request.config.delivery.zone).date()
        try:
            # One fixed view for the whole message: knowledge approved while it is answered
            # changes the next message, never this one.
            retriever = _pinned(self._retriever)
            found, passages = self._passages(retriever, query, today)
            context = _earlier_question(message)
            if context and not any(
                p.score >= self._min_score or p.phrase_match or p.keyword for p in passages
            ):
                # A follow-up ("and on Sunday?") may name nothing the knowledge
                # is about: look again with the question it follows, so the
                # generator is given the entry that question was about.
                found, passages = self._passages(retriever, f"{context}\n{query}", today)
        except Exception as exc:
            logger.warning(
                "retrieval failed for %s: %s", message.provider_message_id, type(exc).__name__
            )
            return HandlerResult.hand_off(
                self.name, f"retrieval failed ({type(exc).__name__})", code="retrieval_failed"
            )

        # Answering from the whole knowledge gives the generator every entry,
        # so there an entry is used only once the answer cites it (below).
        given = set() if self._picks else {id(p) for p in passages}
        retrieved = _retrieved(found, given)
        if not passages:
            return HandlerResult.hand_off(
                self.name,
                f"no knowledge entry scored at least {self._min_score:.2f}",
                retrieved=retrieved,
                code="low_score",
            )

        language = request.decision.language
        policy = request.config.triage
        generation = GenerationRequest(
            question=message.text,
            subject=message.subject,
            passages=passages,
            language=language,
            language_name=policy.languages.get(language, policy.languages[policy.default_language]),
            instructions=render_answer_instructions(
                request.config,
                language,
                cite_sources=self._picks,
                earlier=bool(message.history),
            ),
            channel_kind=message.channel_kind,
            inbox=message.inbox,
            history=message.history,
            purpose=request.purpose,
        )
        try:
            text = self._generator.generate(generation).strip()
        except Exception as exc:
            logger.warning(
                "generator failed for %s: %s", message.provider_message_id, type(exc).__name__
            )
            return HandlerResult.hand_off(
                self.name,
                _generator_failure(self._generator.name, exc),
                retrieved=retrieved,
                code="generator_failed",
            )
        if self._picks:
            text, passages = take_citations(text, passages)
            retrieved = _retrieved(found, {id(p) for p in passages})
        if not text or REFUSAL_SENTINEL in text:
            return HandlerResult.hand_off(
                self.name,
                "the generator found the context insufficient",
                retrieved=retrieved,
                code="context_insufficient",
            )
        if not passages:
            return HandlerResult.hand_off(
                self.name,
                "the answer cited no knowledge entry",
                retrieved=retrieved,
                code="nothing_cited",
            )
        unlisted = unlisted_contacts(text, request.config.knowledge)
        if unlisted:
            return HandlerResult.hand_off(
                self.name,
                f"the answer gives an unlisted {' and '.join(unlisted)}",
                retrieved=retrieved,
                code="unlisted_contact",
            )
        if self._picks and states_acceptance(text):
            return HandlerResult.hand_off(
                self.name,
                "the answer says someone is accepted",
                retrieved=retrieved,
                code="states_acceptance",
            )

        sources = tuple(
            Source(
                p.entry.id,
                p.entry.title,
                p.score,
                p.entry.url,
                f"{p.entry.title}\n{p.entry.text}",
                p.phrase_match,
            )
            for p in passages
        )
        code = language if language in policy.languages else policy.default_language
        sign_off = request.config.voice.for_language(code).sign_off or ""
        return HandlerResult.reply(
            self.name, text, sources=sources, retrieved=retrieved, sign_off=sign_off
        )


def _earlier_question(message: IncomingMessage) -> str:
    """The sender's own latest earlier message in the conversation, or empty."""
    for turn in reversed(message.history):
        if turn.role == "customer":
            return turn.text
    return ""


def _retrieved(found: Sequence[Passage], used: set[int]) -> tuple[Retrieved, ...]:
    return tuple(Retrieved(p.entry.id, round(p.score, 4), id(p) in used) for p in found)


class HandlerRegistry:
    """Which handler answers which category. Anything unlisted gets ``default``."""

    def __init__(self, handlers: Mapping[str, Handler], *, default: Handler | None = None) -> None:
        self._handlers = MappingProxyType(dict(handlers))
        self.default: Handler = default if default is not None else HandOff()

    def for_category(self, category: str) -> Handler:
        """The handler for ``category``."""
        return self._handlers.get(category, self.default)

    def grounded(self, category: str) -> GroundedAnswer | None:
        """The knowledge-answering handler for ``category``, else any registered one, else None.

        A reply a person asked for is written from the knowledge whatever the topic, so a
        category with a template or no handler still has one.
        """
        own = self._handlers.get(category)
        if isinstance(own, GroundedAnswer):
            return own
        return next(
            (h for _, h in sorted(self._handlers.items()) if isinstance(h, GroundedAnswer)), None
        )

    def validate(self, config: ClientConfig) -> None:
        """Raise :class:`ConfigError` for a handler that could never run.

        That is one registered for a category the table does not list, or for
        one that can never be auto-answered.
        """
        problems = []
        for category in self._handlers:
            rule = config.triage.category(category)
            if rule is None:
                problems.append(f"handler registered for unknown category {category!r}")
            elif not rule.auto_answer:
                problems.append(
                    f"handler registered for {category!r}, which can never be auto-answered"
                )
        if problems:
            raise ConfigError(problems)
