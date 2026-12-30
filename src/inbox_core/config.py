"""Per-client configuration: typed, validated, loadable from TOML or YAML.

The category table is data, not code. Each client names its categories, says
which of them may ever be answered automatically and where the rest escalate,
and sets the confidence threshold and the supported languages. The tier rules
that read the table live in :mod:`inbox_core.triage` and are the same for every
client.

Validation runs whenever a config object is built, from a file or in Python,
and reports every problem at once. It refuses anything that could auto-answer
without a confidence threshold, any unknown tier, duplicate categories, and a
fallback category that would not reach a person.
"""

from __future__ import annotations

import copy
import dataclasses
import math
import re
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from inbox_core.acceptance import states_acceptance
from inbox_core.delivery import DeliveryMode, ModeSettings
from inbox_core.fixed_replies import IDENTITY_LANGUAGES, IDENTITY_TEXTS, STILL_WAITING_TEXTS
from inbox_core.knowledge import fold, is_public_url
from inbox_core.payments import check_payment_details
from inbox_core.prices import check_prices

__all__ = [
    "AGENT_ICONS",
    "DEFAULT_DISCLOSURE_AFTER_HOURS",
    "DEFAULT_HISTORY_CHARS",
    "DEFAULT_LINKS_LABEL",
    "DEFAULT_NOTIFY_EVENTS",
    "DEFAULT_REENGAGE_AFTER_HOURS",
    "DEFAULT_WHOLE_MAX_TOKENS",
    "ESCALATION_TIERS",
    "KNOWLEDGE_ANSWERING",
    "KNOWLEDGE_SOURCE_TYPES",
    "MAX_AGENT_NAME",
    "MAX_BACKSTOP_REPLIES",
    "MAX_BUTTON_WORDS",
    "MAX_DISCLOSURE",
    "MAX_DISCLOSURE_AFTER_HOURS",
    "MAX_HISTORY_CHARS",
    "MAX_HISTORY_TURNS",
    "MAX_INSTAGRAM_POSTS",
    "MAX_LINKS_LABEL",
    "MAX_MENU_BUTTONS",
    "MAX_NEXT_BUTTONS",
    "MAX_PUBLISHED_MONEY_TOPICS",
    "MAX_REENGAGE_AFTER_HOURS",
    "MAX_SIGN_OFF",
    "MAX_SMOKE_QUESTION",
    "MAX_SMOKE_QUESTIONS",
    "MAX_VOICE_TONE",
    "NOTIFY_EVENTS",
    "PERSON_BUTTON",
    "PERSON_WORDS",
    "PRICE_POLICIES",
    "VOICE_EMOJI",
    "VOICE_FORMALITY",
    "VOICE_WARMTH",
    "AgentIdentity",
    "CategoryRule",
    "ClientConfig",
    "ConfigError",
    "DeliveryPolicy",
    "EscalationTier",
    "HistoryPolicy",
    "KnowledgeAnswering",
    "KnowledgePolicy",
    "KnowledgeSource",
    "KnowledgeSourceType",
    "NotificationPolicy",
    "NotifyEvent",
    "Organisation",
    "PricePolicy",
    "QuickButton",
    "QuickRepliesPolicy",
    "QuietHours",
    "SmokeCheck",
    "SuggestionsPolicy",
    "TriagePolicy",
    "VoiceEmoji",
    "VoiceFormality",
    "VoicePolicy",
    "VoiceStyle",
    "VoiceWarmth",
    "fold_words",
    "load_config",
    "load_voice",
    "migrate_retired_settings",
    "read_config_mapping",
]

EscalationTier = Literal["needs_admin", "needs_executive", "skip"]
"""Where a category goes when it is not answered automatically."""

ESCALATION_TIERS: tuple[EscalationTier, ...] = ("needs_admin", "needs_executive", "skip")

PricePolicy = Literal["always_hand_off", "published_prices_only"]
"""What happens to a message that asks what something costs. See :class:`TriagePolicy`."""

PRICE_POLICIES: tuple[PricePolicy, ...] = ("always_hand_off", "published_prices_only")

MAX_HISTORY_TURNS = 20
"""The most earlier messages ``history.turns`` may ask for."""

MAX_HISTORY_CHARS = 2000
"""The longest an earlier message may be shown, in ``history.max_chars``."""

DEFAULT_HISTORY_CHARS = 500
"""How much of each earlier message is shown unless ``history.max_chars`` says."""

MAX_BACKSTOP_REPLIES = 10
"""The most automatic replies per conversation a client reading history may allow.

With history the hand-off after an answer that did not land is the real stop;
the reply cap only ends loops, so a larger number would stop nothing.
"""

MAX_PUBLISHED_MONEY_TOPICS = 12
"""The most ``triage.published_money_topics`` a client may name."""

MAX_PUBLISHED_MONEY_TOPIC = 120
"""The longest one ``triage.published_money_topics`` entry may be, in characters."""

DEFAULT_REENGAGE_AFTER_HOURS = 12.0
"""How long a hand-off may go unanswered before the assistant takes the visitor's next message."""

MAX_REENGAGE_AFTER_HOURS = 720.0
"""The longest ``delivery.reengage_after_hours`` a client may set: 30 days."""

DEFAULT_DISCLOSURE_AFTER_HOURS = 24.0
"""How long the assistant may be quiet in a conversation before it says again that it is automated.

A day, the length of Meta's standard reply window: a visitor coming back after
it is effectively starting a new conversation, while one replying within it is
still in the same sitting and is not told twice.
"""

MAX_DISCLOSURE_AFTER_HOURS = 720.0
"""The longest ``delivery.disclosure_after_hours`` a client may set: 30 days."""

AGENT_PLACEHOLDER = "{agent}"
"""What a disclosure line writes where the assistant's name goes."""

MAX_DISCLOSURE = 200
"""The longest ``delivery.disclosure`` text a client may write, in characters."""

DEFAULT_LINKS_LABEL = "More:"
"""The words before a reply's public links when a client sets none."""

MAX_LINKS_LABEL = 40
"""The longest ``delivery.links_label`` a client may set."""

RESERVED_LANGUAGE = "other"
"""The language code a classifier reports for anything unsupported."""

_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_LANGUAGE = re.compile(r"^[a-z]{2,3}(-[a-z0-9]{2,8})?$")


class ConfigError(ValueError):
    """A configuration does not satisfy its contract. Lists every problem found."""

    def __init__(self, problems: Iterable[str], source: str = "configuration") -> None:
        self.problems = tuple(problems)
        self.source = source
        super().__init__(
            f"{len(self.problems)} problem(s) in {source}:\n  - " + "\n  - ".join(self.problems)
        )


@dataclass(frozen=True)
class Organisation:
    """Who the assistant answers for. Rendered into the classifier prompts.

    ``summary`` is one phrase a model can use to understand what the inbox is
    for, such as "a volunteer-run lending library for tools".
    """

    name: str
    summary: str

    def __post_init__(self) -> None:
        problems = [
            f"organisation.{name} must be a non-empty string"
            for name in ("name", "summary")
            if not isinstance(getattr(self, name), str) or not getattr(self, name).strip()
        ]
        if problems:
            raise ConfigError(problems)


AGENT_ICONS: tuple[str, ...] = ("heart", "star", "leaf", "sun")
"""The icons a client may pick; each has an image the seed puts on the assistant's Chatwoot bot."""

MAX_AGENT_NAME = 40
"""The longest ``agent.name``, in characters: Chatwoot shows it beside every answer."""


@dataclass(frozen=True)
class AgentIdentity:
    """The assistant's name and icon, as staff and visitors see them: ``[agent]``.

    Both are optional. The seed sets them on Chatwoot's agent bot (its name and
    avatar), so a visitor and a person on the team see the same one, and
    ``{agent}`` in a disclosure line becomes the name.
    """

    name: str | None = None
    icon: str | None = None

    def __post_init__(self) -> None:
        problems = list(agent_problems(self.name, self.icon))
        if problems:
            raise ConfigError(problems)


def agent_problems(name: object, icon: object, where: str = "agent") -> Iterable[str]:
    """What is wrong with an assistant name and icon; the console checks a request with this too."""
    if name is not None:
        if not isinstance(name, str) or not name.strip():
            yield f"{where}.name must be a non-empty string"
        elif len(name) > MAX_AGENT_NAME:
            yield f"{where}.name must be at most {MAX_AGENT_NAME} characters"
        elif name != name.strip() or any(ord(c) < 32 or c in "{}" for c in name):
            yield f"{where}.name must be one line of plain text without braces"
    if icon is not None and (not isinstance(icon, str) or icon not in AGENT_ICONS):
        yield f"{where}.icon must be one of {', '.join(AGENT_ICONS)}"


@dataclass(frozen=True)
class CategoryRule:
    """One row of the category table.

    ``auto_answer`` says whether a message in this category may ever be
    answered without a person; even then the tier rules can still escalate it.
    ``escalates_to`` is where it goes otherwise. The defaults are the safe
    ones: not auto-answered, and handled by a person.
    """

    name: str
    description: str
    auto_answer: bool = False
    escalates_to: EscalationTier = "needs_admin"


def _threshold_problem(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        return "confidence_threshold must be a number"
    if not math.isfinite(value) or not 0.0 < value <= 1.0:
        return "confidence_threshold must be greater than 0 and at most 1"
    return None


@dataclass(frozen=True)
class TriagePolicy:
    """The category table, languages and confidence threshold for one client.

    ``languages`` maps a language code to its English name, in order; the
    first is the default, used for a holding message when the language is
    unknown. ``person_languages`` names the languages in that table whose
    messages always go to a person; every other language is answered by the
    assistant, and none is held for a person's approval.
    ``fallback_category`` is the client's catch-all topic: what the audit
    records when the classifier is unavailable, and the topic a message that
    fits no other topic belongs to. A client that answers by default lists
    it as a topic the assistant answers; the hand-off when the classifier is
    unavailable does not depend on it.

    ``prices`` says what happens to a message whose only mention of money is
    a question about what something normally costs:

    - ``always_hand_off`` (the default): like any mention of money, it goes to
      ``needs_executive``. The classifier is not even asked the question.
    - ``published_prices_only``: it is triaged like any other message, so it
      may be auto-answered, and the reply is checked in code
      (:mod:`inbox_core.prices`): a price the reply states that no passage it
      cites states sends the message to ``needs_executive`` instead.

    Refunds, discounts, disputes, negotiation and custom quotes are not price
    questions, so they go to a person under every setting.

    ``published_money_topics`` names money questions whose answer the client
    publishes, the same for everyone, such as "how to give money from inside
    or outside the country" or "what a donation covers". Empty (the default)
    changes nothing. With topics named, the classifier is asked whether every
    mention of money in a message is only a general question about one of
    them; if so, rule 1 of :func:`inbox_core.triage.derive_tier` does not
    escalate it for money, and the rest of the rules apply as for any message.
    A receipt, a confirmation that a payment arrived, a refund, an amount one
    person gave or plans to give, a request for account details and money in
    text addressed to an assistant are never such a question. The reply is
    checked in code before delivery like every reply, and in it every amount
    must be stated in a passage it cites (see :mod:`inbox_core.payments`).
    It does not depend on ``prices``.
    """

    categories: tuple[CategoryRule, ...]
    languages: Mapping[str, str]
    confidence_threshold: float | None
    fallback_category: str
    prices: PricePolicy = "always_hand_off"
    person_languages: tuple[str, ...] = ()
    published_money_topics: tuple[str, ...] = ()
    _by_name: Mapping[str, CategoryRule] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "categories", tuple(self.categories))
        people: object = self.person_languages
        if isinstance(people, list):
            object.__setattr__(self, "person_languages", tuple(people))
        topics: object = self.published_money_topics
        if isinstance(topics, list):
            object.__setattr__(self, "published_money_topics", tuple(topics))
        object.__setattr__(self, "languages", MappingProxyType(dict(self.languages)))
        problems = list(self._problems())
        if problems:
            raise ConfigError(problems)
        by_name = {rule.name: rule for rule in self.categories}
        object.__setattr__(self, "_by_name", MappingProxyType(by_name))

    def _problems(self) -> Iterable[str]:
        if not self.categories:
            yield "triage needs at least one category"
        seen: set[str] = set()
        for rule in self.categories:
            yield from _rule_problems(rule)
            if rule.name in seen:
                yield f"duplicate category {rule.name!r}"
            seen.add(rule.name)

        threshold_problem = _threshold_problem(self.confidence_threshold)
        if threshold_problem:
            yield threshold_problem
        auto = [rule.name for rule in self.categories if rule.auto_answer]
        if auto and self.confidence_threshold is None:
            yield (
                "confidence_threshold is required because these categories may be "
                f"auto-answered: {', '.join(auto)}"
            )

        if not self.languages:
            yield "triage needs at least one supported language"
        for code, name in self.languages.items():
            if code == RESERVED_LANGUAGE:
                yield f"language code {code!r} is reserved for unsupported languages"
            elif not isinstance(code, str) or not _LANGUAGE.match(code):
                yield f"language code {code!r} must be a lower-case code such as 'en' or 'pt-br'"
            if not isinstance(name, str) or not name.strip():
                yield f"language {code!r} needs a name"

        for code in self.person_languages:
            if code not in self.languages:
                yield f"triage.person_languages names unconfigured language {code!r}"
        if self.prices not in PRICE_POLICIES:
            yield f"triage.prices must be one of {', '.join(PRICE_POLICIES)}"
        yield from _topic_problems(self.published_money_topics)

        fallback = next((r for r in self.categories if r.name == self.fallback_category), None)
        if fallback is None:
            yield f"fallback_category {self.fallback_category!r} is not a listed category"
        elif fallback.escalates_to == "skip":
            yield f"fallback_category {self.fallback_category!r} must not be a skipped category"

    def category(self, name: str) -> CategoryRule | None:
        """The rule for ``name``, or None if the table does not list it."""
        return self._by_name.get(name)

    @property
    def default_language(self) -> str:
        """The first configured language."""
        return next(iter(self.languages))

    @property
    def executive_categories(self) -> frozenset[str]:
        """Categories that always go to ``needs_executive``."""
        return frozenset(r.name for r in self.categories if r.escalates_to == "needs_executive")

    @property
    def skip_categories(self) -> frozenset[str]:
        """Categories that are never answered or escalated."""
        return frozenset(r.name for r in self.categories if r.escalates_to == "skip")

    @property
    def auto_answer_categories(self) -> frozenset[str]:
        """Categories that may be answered without a person."""
        return frozenset(r.name for r in self.categories if r.auto_answer)

    def seriousness_order(self) -> tuple[str, ...]:
        """Categories from most to least serious, for the multi-topic prompt rule.

        Executive categories first, then those a person handles, then those
        that may be auto-answered, each group in declaration order. Skipped
        categories are not ranked: a message written by a person is never
        "automated" because it also mentions a newsletter.
        """
        groups: list[list[str]] = [[], [], []]
        for rule in self.categories:
            if rule.escalates_to == "skip":
                continue
            if rule.escalates_to == "needs_executive":
                groups[0].append(rule.name)
            elif rule.auto_answer:
                groups[2].append(rule.name)
            else:
                groups[1].append(rule.name)
        return tuple(name for group in groups for name in group)

    @property
    def answers_prices(self) -> bool:
        """Whether a plain price question may be answered (or drafted) at all."""
        return self.prices != "always_hand_off"

    @property
    def answers_published_money(self) -> bool:
        """Whether a general question about a published money topic may be answered at all."""
        return bool(self.published_money_topics)

    def answers_language(self, code: str) -> bool:
        """Whether a message in ``code`` may be answered by the assistant at all."""
        return code in self.languages and code not in self.person_languages

    def with_threshold(self, threshold: float) -> TriagePolicy:
        """A copy at another confidence threshold, validated like any other."""
        return dataclasses.replace(self, confidence_threshold=threshold)


def _topic_problems(topics: object) -> Iterable[str]:
    where = "triage.published_money_topics"
    if not isinstance(topics, tuple) or not all(isinstance(t, str) for t in topics):
        yield f"{where} must be a list of strings"
        return
    if len(topics) > MAX_PUBLISHED_MONEY_TOPICS:
        yield f"{where} may name at most {MAX_PUBLISHED_MONEY_TOPICS} topics"
    seen: set[str] = set()
    for topic in topics:
        # One line each: a topic is rendered into the classifier's question.
        if not topic.strip() or "\n" in topic or "\r" in topic:
            yield f"{where} entries must be non-empty, one line each"
        elif len(topic) > MAX_PUBLISHED_MONEY_TOPIC:
            yield f"{where} entries must be at most {MAX_PUBLISHED_MONEY_TOPIC} characters"
        key = " ".join(topic.split()).casefold()
        if key in seen:
            yield f"{where} names {topic.strip()!r} twice"
        seen.add(key)


def _rule_problems(rule: CategoryRule) -> Iterable[str]:
    if not isinstance(rule.name, str) or not _NAME.match(rule.name):
        yield (
            f"category name {rule.name!r} must start with a lower-case letter and use "
            "only lower-case letters, digits and underscores (at most 64)"
        )
    if not isinstance(rule.description, str) or not rule.description.strip():
        yield f"category {rule.name!r} needs a description; it is what the classifier is shown"
    # Read as plain objects: a rule built from parsed data or by an untyped
    # caller can hold anything, and that is exactly what this checks.
    auto: object = rule.auto_answer
    tier: object = rule.escalates_to
    if not isinstance(auto, bool):
        yield f"category {rule.name!r}: auto_answer must be true or false"
    if tier == "auto_answer":
        yield (
            f"category {rule.name!r}: escalates_to cannot be auto_answer; set "
            "auto_answer = true and escalates_to = 'needs_admin' instead"
        )
    elif tier not in ESCALATION_TIERS:
        yield (
            f"category {rule.name!r}: unknown tier {tier!r}; expected one of "
            f"{', '.join(ESCALATION_TIERS)}"
        )
    elif auto is True and tier != "needs_admin":
        yield (
            f"category {rule.name!r} may be auto-answered, so it must escalate to "
            f"needs_admin when unsure, not {tier}"
        )


def _template_problems(
    templates: Mapping[str, Mapping[str, str]], policy: TriagePolicy
) -> list[str]:
    problems: list[str] = []
    for name, texts in templates.items():
        if not isinstance(name, str) or not _NAME.match(name):
            problems.append(f"template name {name!r} must be a lower-case identifier")
        if not isinstance(texts, Mapping) or not texts:
            problems.append(f"template {name!r} needs at least one language = text entry")
            continue
        for code, text in texts.items():
            if code not in policy.languages:
                problems.append(f"template {name!r} has text for unconfigured language {code!r}")
            if not isinstance(text, str) or not text.strip():
                problems.append(f"template {name!r} has an empty text for {code!r}")
    return problems


def _positive_int_problem(name: str, value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return f"{name} must be a whole number of at least 1"
    return None


@dataclass(frozen=True)
class DeliveryPolicy:
    """How replies are delivered, and the bounds on them.

    The defaults are the safe ones: ``off``, one bot reply per conversation. ``holding`` is the
    message sent (or held) when a conversation is handed to a person, by
    language; :meth:`ClientConfig.holding_text` falls back to the default
    language. ``timezone`` is the organisation's, for when a day starts.
    ``show_sources`` adds one short line to a grounded reply, linking to the
    public pages (:attr:`inbox_core.knowledge.KnowledgeEntry.url`) of the
    entries it was written from, such as "More: https://example.com/returns".
    Entries without a page are left out, a reply with none gets no line, and
    an entry's id or title never reaches the public. It is off by default; the
    sources are always kept for staff (the audit record, the draft tab and a
    channel's staff note) either way. ``links_label`` is the words before the
    links, by language; :meth:`ClientConfig.links_label` falls back to the
    default language's, then to :data:`DEFAULT_LINKS_LABEL`.

    ``reengage_after_hours`` is how long a hand-off may go unanswered before
    the assistant steps back in when the visitor writes again
    (:mod:`inbox_core.pipeline`, "Stepping back in"); 12 by default, ``0``
    turns it off. ``still_waiting`` is the note sent then, by language, when
    the assistant's rules cannot answer the new message either, and
    ``identity`` is the answer to "are you a bot?"; both replace the built-in
    texts in :mod:`inbox_core.fixed_replies` for the languages they name.

    ``disclosure`` is one line, by language, saying the replies are automated
    (such as "You are talking to the Example Shop bot."; ``{agent}`` becomes
    ``agent.name``, which must then be set), which the pipeline
    puts before the first automatic reply in a conversation and again at the
    start of each later stretch of them (:mod:`inbox_core.pipeline`, "Saying it
    is automated"); :meth:`ClientConfig.disclosure_text` falls back to the
    default language's, which must be set whenever any is. It is empty, and
    off, by default. ``disclosure_after_hours`` is how long the assistant may go
    without an automatic reply in a conversation before its next one starts a
    new stretch; 24 by default, ``0`` leaves only the start of a conversation
    and a person handing it back.

    ``mode`` is the mode for every channel. ``channels`` sets it for one kind
    of channel (``web_widget``, ``messenger``, ``instagram``, ``whatsapp``, ``email`` or
    ``zalo``) and ``inboxes`` for one Chatwoot inbox, by its id; the most specific wins
    (the inbox, then the channel, then ``mode``), and a runtime override comes
    before all three (:class:`inbox_core.delivery.DeliveryModes`). A channel
    or inbox key that is not one is an error. Both are empty by default, so a
    file with only ``mode`` delivers every channel in that mode.
    """

    mode: DeliveryMode = DeliveryMode.OFF
    daily_send_cap: int = 30
    per_sender_daily_cap: int = 2
    max_bot_replies_per_conversation: int = 1
    timezone: str = "UTC"
    holding: Mapping[str, str] = field(default_factory=dict)
    show_sources: bool = False
    links_label: Mapping[str, str] = field(default_factory=dict)
    reengage_after_hours: float = DEFAULT_REENGAGE_AFTER_HOURS
    still_waiting: Mapping[str, str] = field(default_factory=dict)
    identity: Mapping[str, str] = field(default_factory=dict)
    disclosure: Mapping[str, str] = field(default_factory=dict)
    disclosure_after_hours: float = DEFAULT_DISCLOSURE_AFTER_HOURS
    channels: Mapping[str, DeliveryMode] = field(default_factory=dict)
    inboxes: Mapping[str, DeliveryMode] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in (
            "holding",
            "links_label",
            "still_waiting",
            "identity",
            "disclosure",
            "channels",
            "inboxes",
        ):
            object.__setattr__(self, name, MappingProxyType(dict(getattr(self, name))))
        problems = []
        for name, limit in (
            ("reengage_after_hours", MAX_REENGAGE_AFTER_HOURS),
            ("disclosure_after_hours", MAX_DISCLOSURE_AFTER_HOURS),
        ):
            hours: object = getattr(self, name)
            if (
                isinstance(hours, bool)
                or not isinstance(hours, int | float)
                or not math.isfinite(hours)
                or not 0 <= hours <= limit
            ):
                problems.append(
                    f"delivery.{name} must be a number of hours from 0 (off) to {limit:g}"
                )
        for code, text in self.disclosure.items():
            if not isinstance(text, str) or not text.strip():
                problems.append(f"delivery.disclosure has an empty text for {code!r}")
            elif "\n" in text or "\r" in text:
                problems.append(f"delivery.disclosure for {code!r} must be one line")
            elif len(text) > MAX_DISCLOSURE:
                problems.append(
                    f"delivery.disclosure for {code!r} must be at most {MAX_DISCLOSURE} characters"
                )
        for name in ("still_waiting", "identity"):
            for code, text in getattr(self, name).items():
                if not isinstance(text, str) or not text.strip():
                    problems.append(f"delivery.{name} has an empty text for {code!r}")
        for code in sorted(set(self.identity) - IDENTITY_LANGUAGES):
            problems.append(
                f"delivery.identity has text for {code!r}, but the identity question is "
                f"only recognised in {', '.join(sorted(IDENTITY_LANGUAGES))}"
            )
        show_sources: object = self.show_sources
        if not isinstance(show_sources, bool):
            problems.append("delivery.show_sources must be true or false")
        mode: object = self.mode
        if not isinstance(mode, DeliveryMode):
            problems.append("delivery.mode must be one of off, draft, auto")
        else:
            try:
                ModeSettings(mode, self.channels, self.inboxes, where="delivery")
            except ValueError as exc:
                problems.extend(str(exc).split("; "))
        for name in ("daily_send_cap", "per_sender_daily_cap", "max_bot_replies_per_conversation"):
            problem = _positive_int_problem(f"delivery.{name}", getattr(self, name))
            if problem:
                problems.append(problem)
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError, TypeError):
            problems.append(f"delivery.timezone {self.timezone!r} is not a known IANA timezone")
        for code, text in self.holding.items():
            if not isinstance(text, str) or not text.strip():
                problems.append(f"delivery.holding has an empty text for {code!r}")
        for code, label in self.links_label.items():
            if not isinstance(label, str) or not label.strip():
                problems.append(f"delivery.links_label has an empty label for {code!r}")
            elif "\n" in label or "\r" in label:
                problems.append(f"delivery.links_label for {code!r} must be one line")
            elif len(label) > MAX_LINKS_LABEL:
                problems.append(
                    f"delivery.links_label for {code!r} must be at most "
                    f"{MAX_LINKS_LABEL} characters"
                )
        if problems:
            raise ConfigError(problems)

    @property
    def modes(self) -> ModeSettings:
        """The client's layer of delivery modes: ``mode``, ``channels`` and ``inboxes``."""
        return ModeSettings(self.mode, self.channels, self.inboxes, where="delivery")

    @property
    def zone(self) -> ZoneInfo:
        """The organisation's timezone."""
        return ZoneInfo(self.timezone)


NotifyEvent = Literal["hand_off", "draft_held", "reminder"]
"""What a person can be notified about: a hand-off, a held draft, or either left waiting."""

NOTIFY_EVENTS: tuple[NotifyEvent, ...] = ("hand_off", "draft_held", "reminder")

DEFAULT_NOTIFY_EVENTS: frozenset[str] = frozenset({"hand_off", "draft_held"})
"""The events notified when a client names URLs but no events."""

_PLACEHOLDER = re.compile(r"\$\{([A-Z][A-Z0-9_]{0,63})\}")
_SERVICE_VARIABLE = re.compile(r"(?:INBOX_CORE|CHATWOOT)_")
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_SECRET_QUERY = re.compile(
    r"[?&](?:token|password|pass|pwd|secret|key|apikey|api_key|webhook)=(?!&|$)", re.IGNORECASE
)
_CLOCK = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
LINK_FIELDS = ("channel", "thread_key", "conversation_id")
"""The placeholders a ``notifications.link`` template may use."""


def _minutes_of(clock: str) -> int:
    found = _CLOCK.match(clock)
    if found is None:
        raise ValueError(clock)
    return int(found.group(1)) * 60 + int(found.group(2))


@dataclass(frozen=True)
class HistoryPolicy:
    """How much of the conversation so far the assistant reads.

    ``turns`` is how many earlier messages, at most, are read for each message
    (``0``, the default, reads none and changes nothing). ``max_chars`` is how
    much of each is shown. Both bound what is sent to the model: they are the
    client's limit on how much of a conversation leaves for the model
    provider. See :mod:`inbox_core.history`.
    """

    turns: int = 0
    max_chars: int = DEFAULT_HISTORY_CHARS

    def __post_init__(self) -> None:
        problems = []
        for name, value, low, high in (
            ("turns", self.turns, 0, MAX_HISTORY_TURNS),
            ("max_chars", self.max_chars, 50, MAX_HISTORY_CHARS),
        ):
            found: object = value
            if isinstance(found, bool) or not isinstance(found, int) or not low <= found <= high:
                problems.append(f"history.{name} must be a whole number from {low} to {high}")
        if problems:
            raise ConfigError(problems)

    @property
    def enabled(self) -> bool:
        """Whether any earlier message is read."""
        return self.turns > 0


@dataclass(frozen=True)
class SuggestionsPolicy:
    """Whether the assistant writes suggested answers from people's replies.

    ``enabled`` (default off) is the client's choice, kept in a settings version like
    any other setting. On, the service reads a team member's reply and sends the visitor's
    question, that reply and any draft it replaced to the AI model provider, to write one
    suggestion (see :mod:`inbox_core.suggestions`). It needs the dedicated reader agent's
    token, which only an agent's may list messages with.

    ``confirmed_by`` and ``confirmed_at`` record who ticked, and when, that the published
    privacy wording says so. The service stamps them when an administrator turns the switch
    on; a client file that sets ``enabled`` is the deployer's own choice and carries none.
    """

    enabled: bool = False
    confirmed_by: str = ""
    confirmed_at: str = ""

    def __post_init__(self) -> None:
        problems = []
        enabled: object = self.enabled
        if not isinstance(enabled, bool):
            problems.append("suggestions.enabled must be true or false")
        for name in ("confirmed_by", "confirmed_at"):
            value: object = getattr(self, name)
            if not isinstance(value, str) or len(value) > 200:
                problems.append(f"suggestions.{name} must be text of at most 200 characters")
        if problems:
            raise ConfigError(problems)


@dataclass(frozen=True)
class QuietHours:
    """A daily window, in the organisation's timezone, when nobody is notified.

    ``start`` and ``end`` are ``HH:MM``; a window that ends before it starts
    runs past midnight (``22:00`` to ``07:00``).
    """

    start: str
    end: str

    def __post_init__(self) -> None:
        problems = []
        for name in ("start", "end"):
            value: object = getattr(self, name)
            if not isinstance(value, str) or not _CLOCK.match(value):
                problems.append(f"notifications.quiet_hours.{name} must be a time such as '22:00'")
        if not problems and self.start == self.end:
            problems.append("notifications.quiet_hours must not start and end at the same time")
        if problems:
            raise ConfigError(problems)

    def contains(self, hour: int, minute: int) -> bool:
        """Whether the local time ``hour:minute`` falls inside the window."""
        now = hour * 60 + minute
        start, end = _minutes_of(self.start), _minutes_of(self.end)
        if start < end:
            return start <= now < end
        return now >= start or now < end


def _url_problems(index: int, url: object) -> list[str]:
    where = f"notifications.urls[{index}]"
    if not isinstance(url, str) or not url.strip():
        return [f"{where} must be a non-empty string"]
    # Problems never quote the URL: whatever it holds may be a secret.
    names = _PLACEHOLDER.findall(url)
    literal = _PLACEHOLDER.sub("", url)
    problems = []
    if "$" in literal:
        problems.append(f"{where} has a '$' that is not a ${{VARIABLE}} placeholder")
    if not names:
        problems.append(
            f"{where} names no environment variable; put the URL's token, key or password "
            "(or the whole URL) in a ${VARIABLE} placeholder, so the file holds no secret"
        )
    whole = url.strip()
    if not _SCHEME.match(whole) and not _PLACEHOLDER.fullmatch(whole):
        problems.append(f"{where} must start with an Apprise scheme such as json:// or be ${{VAR}}")
    authority = literal.split("://", 1)[1].split("/", 1)[0] if "://" in literal else ""
    if "@" in authority and ":" in authority.split("@", 1)[0]:
        problems.append(f"{where} has a password written into it; use a ${{VARIABLE}} instead")
    if _SECRET_QUERY.search(literal):
        problems.append(f"{where} has a secret query value written into it; use a ${{VARIABLE}}")
    return problems


def _link_problems(link: object) -> list[str]:
    if not isinstance(link, str):
        return ["notifications.link must be a string"]
    if not link:
        return []
    if not link.startswith(("https://", "http://")):
        return ["notifications.link must be an http or https URL template"]
    try:
        link.format(**dict.fromkeys(LINK_FIELDS, "1"))
    except (KeyError, IndexError, ValueError):
        return [
            "notifications.link may use only the placeholders "
            + ", ".join(f"{{{name}}}" for name in LINK_FIELDS)
        ]
    return []


@dataclass(frozen=True)
class NotificationPolicy:
    """Who is told, and when, that a person is needed. Off unless ``urls`` names one.

    ``urls`` are Apprise URLs (https://github.com/caronc/apprise), each with its
    secrets in ``${VARIABLE}`` placeholders that are read from the environment
    when the notifier is built (:mod:`inbox_core.notify`), never written in the
    file. Settings read by :meth:`ClientConfig.from_mapping` may not name one of
    the service's own variables (``INBOX_CORE_*`` or ``CHATWOOT_*``) there,
    so whoever edits the URLs cannot have the service's keys sent to their own
    host. ``events`` picks what is notified: ``hand_off``, ``draft_held``, and
    ``reminder``, which needs ``remind_after_minutes`` and repeats a hand-off or
    held draft that is still waiting that long after. ``quiet_hours`` holds
    notifications back in a daily window. ``link`` is a URL template for the
    conversation, with ``{channel}``, ``{thread_key}`` and ``{conversation_id}``;
    a channel such as Chatwoot supplies its own when it is empty.

    A notification carries the event, the category, tier and reason, and the
    link; never what the sender wrote, their name or their address.
    """

    urls: tuple[str, ...] = ()
    events: frozenset[str] = DEFAULT_NOTIFY_EVENTS
    remind_after_minutes: int | None = None
    quiet_hours: QuietHours | None = None
    link: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "urls", tuple(self.urls))
        problems: list[str] = []
        for index, url in enumerate(self.urls):
            problems.extend(_url_problems(index, url))
        events: object = self.events
        if not isinstance(events, frozenset):
            problems.append("notifications.events must be a set of event names")
        else:
            for name in sorted(str(e) for e in events):
                if name not in NOTIFY_EVENTS:
                    problems.append(
                        f"notifications.events: unknown event {name!r}; expected one of "
                        f"{', '.join(NOTIFY_EVENTS)}"
                    )
            if self.urls and not events:
                problems.append("notifications.events must name at least one event")
            remind: object = self.remind_after_minutes
            if remind is not None:
                if isinstance(remind, bool) or not isinstance(remind, int) or remind < 1:
                    problems.append(
                        "notifications.remind_after_minutes must be a whole number of at least 1"
                    )
                if "reminder" not in events:
                    problems.append(
                        "notifications.remind_after_minutes is set but events has no 'reminder'"
                    )
            elif "reminder" in events:
                problems.append("notifications.events has 'reminder' but no remind_after_minutes")
        quiet: object = self.quiet_hours
        if quiet is not None and not isinstance(quiet, QuietHours):
            problems.append("notifications.quiet_hours must be a table with start and end")
        problems.extend(_link_problems(self.link))
        if problems:
            raise ConfigError(problems)

    @property
    def enabled(self) -> bool:
        """Whether anything is ever notified."""
        return bool(self.urls)

    @property
    def variables(self) -> tuple[str, ...]:
        """The environment variables the URLs read, in order, each once."""
        found = (name for url in self.urls for name in _PLACEHOLDER.findall(url))
        return tuple(dict.fromkeys(found))

    def notifies(self, event: str) -> bool:
        """Whether ``event`` is notified at all."""
        return self.enabled and event in self.events


KnowledgeSourceType = Literal["website", "google_drive", "markdown", "instagram"]
"""Where a knowledge source's text comes from. See :class:`KnowledgeSource`."""

KNOWLEDGE_SOURCE_TYPES: tuple[KnowledgeSourceType, ...] = (
    "website",
    "google_drive",
    "markdown",
    "instagram",
)

MAX_INSTAGRAM_POSTS = 100
"""The most recent posts an ``instagram`` source may be set to read."""

_ACCOUNT_ID = re.compile(r"^[0-9]{5,30}$")
_GENERAL_POSTS = ("skip", "keep")
_PAST_EVENTS = ("keep", "skip")
_DATE_ORDERS = ("dmy", "mdy")

KnowledgeAnswering = Literal["retrieval", "whole"]
"""What a grounded answer is written from. See :class:`KnowledgePolicy`."""

KNOWLEDGE_ANSWERING: tuple[KnowledgeAnswering, ...] = ("retrieval", "whole")

DEFAULT_WHOLE_MAX_TOKENS = 20_000
"""The largest knowledge, in estimated tokens, that whole-knowledge answering accepts.

About twice a 90-entry volunteer organisation's knowledge (about 8,400 tokens),
which costs about $0.006 a message at Gemini Flash-Lite's prices.
"""

_SOURCE_ID = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_FOLDER_ID = re.compile(r"^[A-Za-z0-9_-]{10,}$")
_FOLDER_URL = re.compile(r"^https://drive\.google\.com/(?:drive/(?:u/\d+/)?folders/|open\?id=)")
_REGION = re.compile(r"^[A-Z]{2}$")
_SOURCE_OPTIONS: Mapping[str, tuple[str, ...]] = {
    "website": (
        "url",
        "include",
        "exclude",
        "exclude_sections",
        "link_to_source",
    ),
    "google_drive": (
        "folder",
        "include",
        "exclude",
        "exclude_sections",
        "link_to_source",
    ),
    "markdown": ("path",),
    "instagram": (
        "account_id",
        "max_posts",
        "model",
        "general_posts",
        "past_events",
        "date_order",
        "keep_words",
        "include",
        "exclude",
        "link_to_source",
    ),
}


def _folder_id(folder: str) -> str | None:
    if _FOLDER_ID.match(folder):
        return folder
    if not _FOLDER_URL.match(folder):
        return None
    rest = folder.split("/folders/", 1)[1] if "/folders/" in folder else folder.split("id=", 1)[1]
    found = re.split(r"[/?#&]", rest, maxsplit=1)[0]
    return found if _FOLDER_ID.match(found) else None


def _pattern_problems(where: str, patterns: object) -> list[str]:
    """Problems with a list of regular expressions. Never quotes a pattern."""
    if not isinstance(patterns, tuple) or not all(isinstance(p, str) for p in patterns):
        return [f"{where} must be a list of strings"]
    problems = []
    for index, pattern in enumerate(patterns, start=1):
        try:
            re.compile(pattern)
        except re.error:
            problems.append(f"{where} pattern {index} is not a valid regular expression")
    return problems


@dataclass(frozen=True)
class KnowledgeSource:
    """One place a client's knowledge is synced from, in ``[[knowledge.sources]]``.

    ``type`` picks the adapter and which options apply:

    - ``website``: ``url`` is the site (an absolute https URL); its pages are
      the ones its sitemap lists under that URL.
      ``include`` and ``exclude`` are shell-style patterns such as
      ``"/careers/*"`` matched against each page's path.
    - ``google_drive``: ``folder`` is a link-shared folder's link or id; its
      Google Docs are read. ``include`` and ``exclude``
      are patterns matched against each document's name, ignoring case.
    - ``markdown``: ``path`` is a hand-written knowledge file, relative to the
      configuration file, in the ``## <id> <title>`` format. Its entries win
      over synced ones with the same id or title.
    - ``instagram``: ``account_id`` is an Instagram professional account's id;
      the captions of its ``max_posts`` most recent posts are read through
      Meta's Graph API (see :mod:`inbox_core.knowledge.instagram`), never
      their images. ``include`` and ``exclude`` are patterns matched against
      each post's link path, such as ``"/p/AbC123/"``. Each caption loses
      personal names, handles and contact details first; a capitalised word
      is kept only if it is a common word, a calendar word, a word of the
      organisation's name or one of ``keep_words`` (place names, the
      organisation's programmes). An event post's date is read from its
      caption, with numeric dates read in ``date_order`` (``"dmy"``, the
      default, or ``"mdy"``); ``model``, a LiteLLM model name, optionally
      decides which posts announce or report an event and on which of the
      caption's dates. An upcoming event expires after its last day; a past one
      is worded as past and listed in one "Recent past events" entry, or left
      out with ``past_events = "skip"``. A post
      that is no event, or has no usable date, is left out unless
      ``general_posts = "keep"``.

    ``exclude_sections`` are regular expressions matched against every heading
    above a section as well as its own, so excluding a heading excludes the
    sections under it. A heading that every headed section of a document sits
    under, such as a page's title, is matched only for the text directly
    beneath it, never for the sections below. ``link_to_source`` gives each entry the public link of
    its page, document or post (on by default for a website, off otherwise).
    """

    id: str
    type: KnowledgeSourceType
    url: str = ""
    folder: str = ""
    path: str = ""
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    exclude_sections: tuple[str, ...] = ()
    link_to_source: bool | None = None
    account_id: str = ""
    max_posts: int = 50
    model: str = ""
    general_posts: str = "skip"
    past_events: str = "keep"
    date_order: str = "dmy"
    keep_words: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("include", "exclude", "exclude_sections", "keep_words"):
            value = getattr(self, name)
            if isinstance(value, list):
                object.__setattr__(self, name, tuple(value))
        if self.link_to_source is None:
            object.__setattr__(self, "link_to_source", self.type == "website")
        problems = list(self._problems())
        if problems:
            raise ConfigError(problems)

    def _problems(self) -> Iterable[str]:
        if not isinstance(self.id, str) or not _SOURCE_ID.match(self.id):
            yield (
                f"knowledge source id {self.id!r} must start with a lower-case letter and use "
                "only lower-case letters, digits and hyphens (at most 32)"
            )
            return
        where = f"knowledge source {self.id!r}"
        if self.type not in KNOWLEDGE_SOURCE_TYPES:
            yield (
                f"{where}: unknown type {self.type!r}; expected one of "
                f"{', '.join(KNOWLEDGE_SOURCE_TYPES)}"
            )
            return
        options = _SOURCE_OPTIONS[self.type]
        defaults = {field.name: field.default for field in dataclasses.fields(self)}
        for name in (
            "url",
            "folder",
            "path",
            "include",
            "exclude",
            "exclude_sections",
            "account_id",
            "max_posts",
            "model",
            "general_posts",
            "past_events",
            "date_order",
            "keep_words",
        ):
            if name not in options and getattr(self, name) != defaults[name]:
                yield f"{where}: {name} does not apply to a {self.type} source"
        if self.type == "website" and not is_public_url(self.url):
            yield f"{where}: url must be an absolute https URL with a host"
        if self.type == "google_drive" and (
            not isinstance(self.folder, str) or _folder_id(self.folder) is None
        ):
            yield f"{where}: folder must be a Google Drive folder link or id"
        if self.type == "markdown":
            path: object = self.path
            parts = Path(path).parts if isinstance(path, str) and path.strip() else ()
            if not parts or Path(str(path)).is_absolute() or ".." in parts:
                yield f"{where}: path must name a file relative to the configuration"
        if self.type == "instagram":
            yield from self._instagram_problems(where)
        for name in ("include", "exclude"):
            value: object = getattr(self, name)
            if not isinstance(value, tuple) or not all(isinstance(v, str) and v for v in value):
                yield f"{where}: {name} must be a list of non-empty patterns"
        yield from _pattern_problems(f"{where}: exclude_sections", self.exclude_sections)
        if not isinstance(self.link_to_source, bool):
            yield f"{where}: link_to_source must be true or false"

    def _instagram_problems(self, where: str) -> Iterable[str]:
        account: object = self.account_id
        if not isinstance(account, str) or not _ACCOUNT_ID.match(account):
            yield f"{where}: account_id must be the Instagram account's numeric id, as a string"
        posts: object = self.max_posts
        if (
            isinstance(posts, bool)
            or not isinstance(posts, int)
            or not 1 <= posts <= MAX_INSTAGRAM_POSTS
        ):
            yield f"{where}: max_posts must be a whole number from 1 to {MAX_INSTAGRAM_POSTS}"
        model: object = self.model
        if not isinstance(model, str) or model != model.strip() or "\n" in model:
            yield f"{where}: model must be a LiteLLM model name, or empty for none"
        for name, choices in (
            ("general_posts", _GENERAL_POSTS),
            ("past_events", _PAST_EVENTS),
            ("date_order", _DATE_ORDERS),
        ):
            if getattr(self, name) not in choices:
                yield f"{where}: {name} must be one of {', '.join(choices)}"
        words: object = self.keep_words
        if not isinstance(words, tuple) or not all(isinstance(w, str) and w.strip() for w in words):
            yield f"{where}: keep_words must be a list of non-empty words or phrases"

    @property
    def folder_id(self) -> str:
        """The Drive folder's id, from its link or as given. Empty for other types."""
        return _folder_id(self.folder) or "" if self.type == "google_drive" else ""

    @property
    def links_to_source(self) -> bool:
        """Whether entries carry the public link of their page or document."""
        return bool(self.link_to_source)


@dataclass(frozen=True)
class KnowledgePolicy:
    """Where a client's knowledge base is synced from, and what may never be in it.

    ``sources`` are read in order by ``python -m inbox_core.knowledge sync``,
    which rebuilds the knowledge file from scratch each time. Before anything
    is written, a gate refuses the whole sync if any entry looks like it holds
    a secret or personal data: a password or lock code, an access key, an
    email address, a phone number (found with ``phonenumbers`` in the formats
    of ``phone_regions``, and in international format from anywhere), or a
    match for one of the client's own ``deny`` regular expressions. ``allow``
    lists values that are public on purpose, such as the organisation's own
    published email address or phone number, which the gate then lets through;
    with it set, a grounded answer may give the organisation's own contact
    details when the context states them, and any answer giving one it does
    not list goes to a person.

    ``min_score`` is how well a passage must match a question (in the
    retriever's BM25 units) before an answer may use it; below it the message
    goes to a person. A phrase match, a question that is exactly an entry's
    title or keyword, is used whatever its score. Unset, whoever builds the
    answerer chooses: the service uses 2.0 and the groundedness eval 1.0. The
    eval's ``calibrate`` sweep shows what each value would have let through.

    ``answering`` is what a grounded answer is written from. ``"retrieval"``,
    the default, gives the generator the few best-matching passages.
    ``"whole"`` gives it every entry, whatever the question, and the reply
    cites the entries it used; ``min_score`` then does not apply. It answers
    short, casual questions that share no words with the entry that answers
    them, at the price of sending the whole knowledge with every message, so
    it is for a small knowledge base: one over ``whole_max_tokens`` (an
    estimate, see :func:`inbox_core.knowledge.estimate_tokens`) is refused
    with a :class:`ConfigError` by the knowledge sync, the service and the
    groundedness eval (:meth:`check_whole_knowledge`).
    """

    sources: tuple[KnowledgeSource, ...] = ()
    phone_regions: tuple[str, ...] = ("US",)
    allow: tuple[str, ...] = ()
    deny: tuple[str, ...] = ()
    min_score: float | None = None
    answering: KnowledgeAnswering = "retrieval"
    whole_max_tokens: int = DEFAULT_WHOLE_MAX_TOKENS

    def __post_init__(self) -> None:
        for name in ("sources", "phone_regions", "allow", "deny"):
            value = getattr(self, name)
            if isinstance(value, list):
                object.__setattr__(self, name, tuple(value))
        problems = []
        ids = [source.id for source in self.sources]
        for duplicate in sorted({i for i in ids if ids.count(i) > 1}):
            problems.append(f"duplicate knowledge source id {duplicate!r}")
        regions: object = self.phone_regions
        if not isinstance(regions, tuple) or not all(
            isinstance(r, str) and _REGION.match(r) for r in regions
        ):
            problems.append(
                "knowledge.phone_regions must be a list of two-letter region codes such as 'US'"
            )
        allow: object = self.allow
        if not isinstance(allow, tuple) or not all(isinstance(a, str) and a.strip() for a in allow):
            problems.append("knowledge.allow entries must be non-empty strings")
        problems.extend(_pattern_problems("knowledge.deny", self.deny))
        score: object = self.min_score
        if score is not None:
            if (
                isinstance(score, bool)
                or not isinstance(score, int | float)
                or not math.isfinite(score)
                or score < 0
            ):
                problems.append("knowledge.min_score must be a number of at least 0")
            else:
                object.__setattr__(self, "min_score", float(score))
        if self.answering not in KNOWLEDGE_ANSWERING:
            problems.append(f"knowledge.answering must be one of {', '.join(KNOWLEDGE_ANSWERING)}")
        limit: object = self.whole_max_tokens
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            problems.append("knowledge.whole_max_tokens must be a whole number of at least 1")
        if problems:
            raise ConfigError(problems)

    def check_whole_knowledge(self, tokens: int) -> None:
        """Raise :class:`ConfigError` if whole-knowledge answering is on and ``tokens`` is too many.

        ``tokens`` is the knowledge's estimated size. Nothing is checked when
        ``answering`` is ``"retrieval"``.
        """
        if self.answering == "whole" and tokens > self.whole_max_tokens:
            raise ConfigError(
                [
                    f"knowledge.answering is 'whole', but the knowledge is about {tokens} "
                    f"tokens, over knowledge.whole_max_tokens ({self.whole_max_tokens}); "
                    "raise the limit or answer with 'retrieval'"
                ]
            )

    @property
    def enabled(self) -> bool:
        """Whether any source is configured."""
        return bool(self.sources)


VoiceFormality = Literal["casual", "neutral", "formal"]
"""How formally a reply is written. See :class:`VoiceStyle`."""

VOICE_FORMALITY: tuple[VoiceFormality, ...] = ("casual", "neutral", "formal")

VoiceWarmth = Literal["reserved", "warm", "very_warm"]
"""How warmly a reply is written. See :class:`VoiceStyle`."""

VOICE_WARMTH: tuple[VoiceWarmth, ...] = ("reserved", "warm", "very_warm")

VoiceEmoji = Literal["none", "few", "many"]
"""How many emoji a reply may use. See :class:`VoiceStyle`."""

VOICE_EMOJI: tuple[VoiceEmoji, ...] = ("none", "few", "many")

MAX_VOICE_TONE = 400
"""The longest ``voice.tone`` a client may write, in characters."""

MAX_SIGN_OFF = 60
"""The longest ``voice.sign_off`` a client may write, in characters."""

_VOICE_KEYS = ("tone", "formality", "warmth", "emoji", "sign_off")
_ADDRESS = re.compile(r"@|://|\bwww\.", re.IGNORECASE)


@dataclass(frozen=True)
class VoiceStyle:
    """How a reply reads in one language. Every setting is optional; None leaves it as it was.

    ``tone`` is the client's own words for how replies should sound, such as
    "cheerful and down to earth, short sentences", at most
    :data:`MAX_VOICE_TONE` characters. ``formality`` is ``casual``,
    ``neutral`` or ``formal``; ``warmth`` is ``reserved``, ``warm`` or
    ``very_warm``; ``emoji`` is ``none``, ``few`` or ``many``. These four are
    style for the model, written below every answer rule
    (:func:`inbox_core.prompts.render_answer_instructions`), so they can
    change how a reply is worded and never what it says.

    ``sign_off`` is one line, at most :data:`MAX_SIGN_OFF` characters, that
    the pipeline adds to the end of a grounded reply, after the model wrote it
    and before any public links. It is the client's fixed text, like a
    template, so it may hold no digit, email address, link, currency or
    payment detail, and may not say anyone is accepted: every reply would
    then be handed to a person.

    Validated by :class:`VoicePolicy`, which knows where each style sits.
    """

    tone: str | None = None
    formality: VoiceFormality | None = None
    warmth: VoiceWarmth | None = None
    emoji: VoiceEmoji | None = None
    sign_off: str | None = None

    @property
    def enabled(self) -> bool:
        """Whether any setting is set."""
        return any(getattr(self, name) is not None for name in _VOICE_KEYS)

    def over(self, base: VoiceStyle) -> VoiceStyle:
        """A copy with each unset setting taken from ``base``."""
        return VoiceStyle(
            **{
                name: getattr(self, name)
                if getattr(self, name) is not None
                else getattr(base, name)
                for name in _VOICE_KEYS
            }
        )


def _style_problems(where: str, style: VoiceStyle) -> Iterable[str]:
    tone: object = style.tone
    if tone is not None:
        if not isinstance(tone, str) or not tone.strip():
            yield f"{where}.tone must be a non-empty string"
        elif len(tone) > MAX_VOICE_TONE:
            yield f"{where}.tone must be at most {MAX_VOICE_TONE} characters"
    for name, choices in (
        ("formality", VOICE_FORMALITY),
        ("warmth", VOICE_WARMTH),
        ("emoji", VOICE_EMOJI),
    ):
        value: object = getattr(style, name)
        if value is not None and value not in choices:
            yield f"{where}.{name} must be one of {', '.join(choices)}"
    yield from _sign_off_problems(f"{where}.sign_off", style.sign_off)


def _sign_off_problems(where: str, sign_off: object) -> Iterable[str]:
    # Never quotes the sign-off: problems name the rule it breaks.
    if sign_off is None:
        return
    if not isinstance(sign_off, str) or not sign_off.strip():
        yield f"{where} must be a non-empty string"
        return
    if "\n" in sign_off or "\r" in sign_off:
        yield f"{where} must be one line"
    if len(sign_off) > MAX_SIGN_OFF:
        yield f"{where} must be at most {MAX_SIGN_OFF} characters"
    # Added to every grounded reply after the model, so nothing in it may be
    # what the reply checks hand to a person: a price or currency, a payment
    # detail, a contact detail, a link or a place on the team.
    if any(character.isdigit() for character in sign_off):
        yield f"{where} must not hold a digit"
    if _ADDRESS.search(sign_off):
        yield f"{where} must not hold an address or a link"
    if states_acceptance(sign_off):
        yield f"{where} must not say anyone is accepted"
    if check_prices(sign_off, (), price_question=False).prices:
        yield f"{where} must not name a currency"
    if check_payment_details(sign_off, ()).details:
        yield f"{where} must not hold a payment detail"


@dataclass(frozen=True)
class VoicePolicy:
    """How a client's replies read: ``[voice]``, with ``[voice.languages.<code>]`` overrides.

    ``style`` is the top-level :class:`VoiceStyle`; ``languages`` maps a
    configured language code to a style whose settings win over it for
    replies in that language (:meth:`for_language`). Unset, the default,
    nothing changes: the answer instructions are what they were and no
    sign-off is added.

    A voice shapes only how a reply reads. It is never shown to the
    classifier, so it cannot change a tier or a hand-off, and every check in
    code (grounding, citations, contact details, acceptance, prices and
    payment details) runs on the reply as it does without one.
    """

    style: VoiceStyle = field(default_factory=VoiceStyle)
    languages: Mapping[str, VoiceStyle] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "languages", MappingProxyType(dict(self.languages)))
        problems = list(self._problems())
        if problems:
            raise ConfigError(problems)

    def _problems(self) -> Iterable[str]:
        style: object = self.style
        if not isinstance(style, VoiceStyle):
            yield "voice must be a table"
        else:
            yield from _style_problems("voice", style)
        for code, override in self.languages.items():
            where = f"voice.languages.{code}"
            # Read as a plain object: a caller in Python can pass anything.
            found: object = override
            if not isinstance(found, VoiceStyle):
                yield f"{where} must be a table"
            else:
                yield from _style_problems(where, found)

    @property
    def enabled(self) -> bool:
        """Whether any setting is set, for any language."""
        return self.style.enabled or any(style.enabled for style in self.languages.values())

    def for_language(self, language: str) -> VoiceStyle:
        """The style for replies in ``language``: its own settings, then the top level's."""
        override = self.languages.get(language)
        return self.style if override is None else override.over(self.style)


MAX_SMOKE_QUESTION = 500
"""The longest smoke question, in characters: one short question, as a visitor writes it."""

MAX_SMOKE_QUESTIONS = 3
"""The most known questions a client may name: each is one more conversation on every channel."""


@dataclass(frozen=True)
class SmokeCheck:
    """One known question, and what a correct answer to it must say.

    The demo bundle's smoke test (``deploy/demo/demo.sh smoke``, which gates
    every deploy) asks ``question`` on the website chat and on every connected
    Messenger, Instagram and WhatsApp inbox, and passes only when each answer contains
    every phrase in ``answer_contains`` (ignoring case, accents and spacing)
    and the service kept the knowledge it answered from. Pick a question the
    knowledge answers plainly, and phrases any correct wording of the answer
    keeps, such as the days it names rather than how it writes the hours. The
    core itself never reads it. A client may name up to
    :data:`MAX_SMOKE_QUESTIONS` of them (:attr:`ClientConfig.smoke_checks`).
    """

    question: str
    answer_contains: tuple[str, ...]

    def __post_init__(self) -> None:
        phrases: object = self.answer_contains
        if isinstance(phrases, list):
            phrases = tuple(phrases)
            object.__setattr__(self, "answer_contains", phrases)
        problems = []
        question: object = self.question
        if not isinstance(question, str) or not question.strip():
            problems.append("smoke.question must be a non-empty string")
        elif len(question) > MAX_SMOKE_QUESTION:
            problems.append(f"smoke.question must be at most {MAX_SMOKE_QUESTION} characters")
        if (
            not isinstance(phrases, tuple)
            or not phrases
            or not all(isinstance(p, str) and p.strip() for p in phrases)
        ):
            problems.append("smoke.answer_contains must be a list of at least one non-empty string")
        if problems:
            raise ConfigError(problems)


PERSON_BUTTON = "person"
"""The id of the built-in "Talk to a person" button, on every menu; its words may be replaced."""

PERSON_WORDS: Mapping[str, str] = MappingProxyType(
    {"en": "Talk to a person", "vi": "Gặp nhân viên"}
)
"""The built-in words of :data:`PERSON_BUTTON`, by language."""

MAX_MENU_BUTTONS = 10
"""The most buttons in one menu, "Talk to a person" included: WhatsApp's list limit."""

MAX_BUTTON_WORDS = 20
"""The most characters in a button's words: Messenger's quick reply title limit."""

MAX_NEXT_BUTTONS = 3
"""The most next buttons a fixed answer offers: the most WhatsApp draws as reply buttons."""

MAX_PHRASES = 20
"""The most listed phrases for one button."""

MAX_PHRASE = 200
"""The longest listed phrase, in characters."""

MAX_WELCOME = 1000
"""The longest welcome text, in characters."""

_BUTTON_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")


@dataclass(frozen=True)
class QuickButton:
    """One quick reply button: its words, the knowledge entry it answers from, and what follows.

    ``words`` are what the visitor sees and may type, by language. ``entry`` is the id of the
    knowledge entry whose reply a tap sends (:attr:`inbox_core.knowledge.KnowledgeEntry.replies`);
    settings hold no answer text, so a fact is edited in one place. ``phrases`` are typed messages
    that count as a tap. ``next`` are up to :data:`MAX_NEXT_BUTTONS` buttons offered after the
    answer, and ``in_welcome`` puts the button in the menu a greeting gets. The built-in
    :data:`PERSON_BUTTON` has no entry: it hands the conversation to a person.
    """

    id: str
    words: Mapping[str, str]
    entry: str = ""
    phrases: tuple[str, ...] = ()
    next: tuple[str, ...] = ()
    in_welcome: bool = False

    def __post_init__(self) -> None:
        problems = []
        where = f"quick_replies.buttons[{self.id!r}]"
        if not isinstance(self.id, str) or not _BUTTON_ID.fullmatch(self.id):
            problems.append(
                "quick_replies button ids are lower-case letters, digits, hyphens and "
                "underscores, at most 32 characters"
            )
        words: object = self.words
        if not isinstance(words, Mapping) or not words:
            problems.append(f"{where}.words must be a table of words by language")
        else:
            for code, text in words.items():
                if not isinstance(text, str) or not text.strip():
                    problems.append(f"{where}.words.{code} must be non-empty text")
                elif len(text) > MAX_BUTTON_WORDS:
                    problems.append(
                        f"{where}.words.{code} is {len(text)} characters; at most "
                        f"{MAX_BUTTON_WORDS}, Messenger's limit"
                    )
            object.__setattr__(self, "words", MappingProxyType(dict(words)))
        entry: object = self.entry
        if not isinstance(entry, str):
            problems.append(f"{where}.entry must be a knowledge entry id")
        elif self.id == PERSON_BUTTON:
            if self.entry:
                problems.append(f"{where} hands off to a person and names no entry")
        elif not self.entry:
            problems.append(f"{where}.entry must name the knowledge entry it answers from")
        for name in ("phrases", "next"):
            value: object = getattr(self, name)
            if isinstance(value, list):
                value = tuple(value)
                object.__setattr__(self, name, value)
            if not isinstance(value, tuple) or not all(
                isinstance(item, str) and item.strip() for item in value
            ):
                problems.append(f"{where}.{name} must be a list of non-empty strings")
        if isinstance(self.phrases, tuple):
            if len(self.phrases) > MAX_PHRASES:
                problems.append(f"{where}.phrases lists more than {MAX_PHRASES}")
            if any(len(item) > MAX_PHRASE for item in self.phrases if isinstance(item, str)):
                problems.append(f"{where}.phrases are at most {MAX_PHRASE} characters each")
        if isinstance(self.next, tuple):
            if len(self.next) > MAX_NEXT_BUTTONS:
                problems.append(f"{where}.next lists more than {MAX_NEXT_BUTTONS} buttons")
            if len(set(self.next)) != len(self.next):
                problems.append(f"{where}.next lists a button twice")
            if self.id in self.next:
                problems.append(f"{where}.next lists the button itself")
        if self.id == PERSON_BUTTON and self.next:
            problems.append(f"{where} hands off to a person and offers no next buttons")
        in_welcome: object = self.in_welcome
        if not isinstance(in_welcome, bool):
            problems.append(f"{where}.in_welcome must be true or false")
        if problems:
            raise ConfigError(problems)

    def label(self, language: str, default: str) -> str:
        """The button's words in ``language``, else the default language's, else any."""
        return (
            self.words.get(language) or self.words.get(default) or next(iter(self.words.values()))
        )


@dataclass(frozen=True)
class QuickRepliesPolicy:
    """The menu a visitor is offered and the buttons in it, answered from knowledge, not the model.

    ``welcome`` is the text over the menu a greeting gets, by language. ``buttons`` are the
    client's; :data:`PERSON_BUTTON` is added to every menu with its built-in words unless the
    client lists a button of that id, which replaces it. Two levels at most: a welcome button may
    offer ``next`` buttons, and those offer none. Empty (no buttons) means off.
    """

    welcome: Mapping[str, str] = field(default_factory=dict)
    buttons: tuple[QuickButton, ...] = ()

    def __post_init__(self) -> None:
        buttons: object = self.buttons
        if isinstance(buttons, list):
            object.__setattr__(self, "buttons", tuple(buttons))
        welcome: object = self.welcome
        problems = []
        if not isinstance(welcome, Mapping) or not all(
            isinstance(code, str) and isinstance(text, str) and text.strip()
            for code, text in (welcome.items() if isinstance(welcome, Mapping) else ())
        ):
            problems.append("quick_replies.welcome must be a table of non-empty text by language")
        else:
            for code, text in welcome.items():
                if len(text) > MAX_WELCOME:
                    problems.append(
                        f"quick_replies.welcome.{code} is over {MAX_WELCOME} characters"
                    )
            object.__setattr__(self, "welcome", MappingProxyType(dict(welcome)))
        if not self.buttons and self.welcome:
            problems.append("quick_replies.welcome is set but there are no buttons")
        if problems:
            raise ConfigError(problems)
        problems.extend(self._menu_problems())
        if problems:
            raise ConfigError(problems)

    def _menu_problems(self) -> list[str]:
        problems: list[str] = []
        ids = [button.id for button in self.buttons]
        for name in sorted({i for i in ids if ids.count(i) > 1}):
            problems.append(f"quick_replies has two buttons with the id {name!r}")
        if not self.buttons:
            return problems
        known = {button.id for button in self.all_buttons()}
        for button in self.buttons:
            for name in button.next:
                if name not in known:
                    problems.append(
                        f"quick_replies.buttons[{button.id!r}].next names {name!r}, "
                        "which is not a button"
                    )
        if problems:
            return problems
        offered = {name for button in self.buttons for name in button.next}
        for button in self.buttons:
            if button.id in offered and button.next:
                problems.append(
                    f"quick_replies has three levels: {button.id!r} is offered after an answer "
                    "and offers buttons of its own; at most two levels"
                )
        menus = {"the welcome menu": self.welcome_menu()}
        menus.update(
            {f"the menu after {b.id!r}": self.menu_after(b) for b in self.buttons if b.next}
        )
        for title, menu in menus.items():
            if len(menu) > MAX_MENU_BUTTONS:
                problems.append(
                    f"{title} has {len(menu)} buttons; at most {MAX_MENU_BUTTONS}, "
                    "Talk to a person included"
                )
            languages = {code for button in menu for code in button.words}
            for code in sorted(languages):
                seen: dict[str, str] = {}
                for button in menu:
                    words = button.words.get(code)
                    if words is None:
                        continue
                    key = fold_words(words)
                    if key in seen:
                        problems.append(
                            f"{title} has the same {code!r} words on {seen[key]!r} and "
                            f"{button.id!r}"
                        )
                    seen[key] = button.id
        return problems

    @property
    def enabled(self) -> bool:
        """Whether any quick reply is set: a client with no buttons has none."""
        return bool(self.buttons)

    def all_buttons(self) -> tuple[QuickButton, ...]:
        """The client's buttons, then the built-in person button unless they replaced it."""
        if any(button.id == PERSON_BUTTON for button in self.buttons):
            return self.buttons
        return (*self.buttons, QuickButton(PERSON_BUTTON, dict(PERSON_WORDS)))

    def button(self, button_id: str) -> QuickButton | None:
        """The button with this id, or None."""
        return next((b for b in self.all_buttons() if b.id == button_id), None)

    def _with_person(self, buttons: Iterable[QuickButton]) -> tuple[QuickButton, ...]:
        listed = tuple(buttons)
        person = self.button(PERSON_BUTTON)
        if person is None or any(button.id == PERSON_BUTTON for button in listed):
            return listed
        return (*listed, person)

    def welcome_menu(self) -> tuple[QuickButton, ...]:
        """The buttons a greeting is offered, "Talk to a person" last."""
        if not self.buttons:
            return ()
        return self._with_person(b for b in self.buttons if b.in_welcome)

    def menu_after(self, button: QuickButton) -> tuple[QuickButton, ...]:
        """The buttons offered after ``button``'s answer; empty when it offers none."""
        found = [b for name in button.next if (b := self.button(name)) is not None]
        return self._with_person(found) if found else ()

    def every_menu(self) -> tuple[tuple[QuickButton, ...], ...]:
        """The welcome menu, then each menu a button's answer offers."""
        menus = [self.welcome_menu()]
        menus.extend(self.menu_after(b) for b in self.buttons if b.next)
        return tuple(menu for menu in menus if menu)

    def welcome_text(self, language: str, default: str) -> str:
        """The welcome text for ``language``, else the default language's, else any, else empty."""
        return (
            self.welcome.get(language)
            or self.welcome.get(default)
            or next(iter(self.welcome.values()), "")
        )


def fold_words(text: str) -> str:
    """``text`` as a visitor's typing is compared: no case, accents or punctuation."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", fold(text)).split())


@dataclass(frozen=True)
class ClientConfig:
    """Everything a client configures about the core, as one validated object.

    ``templates`` holds fixed replies the client wrote, by template name and
    then by language code, for the :class:`inbox_core.handlers.Template`
    handler. ``notifications`` is off by default. ``knowledge`` names the
    sources a knowledge file is synced from; it is empty by default.
    ``voice`` is how replies read (:class:`VoicePolicy`); it is unset by default.
    ``history`` is how much of the conversation so far is read
    (:class:`HistoryPolicy`); none by default. With it on,
    ``delivery.max_bot_replies_per_conversation`` is a loop backstop and may
    be at most :data:`MAX_BACKSTOP_REPLIES`.
    ``suggestions`` is whether suggested answers are written from people's replies
    (:class:`SuggestionsPolicy`); off by default.
    ``agent`` is the assistant's name and icon (:class:`AgentIdentity`); neither by default.
    ``smoke_checks`` are the known questions the demo bundle's smoke test asks
    on every channel (:class:`SmokeCheck`), in order; empty when the client
    names none. ``smoke`` is the first of them, or None, as before a client
    could name more than one; given only one of the two, the other follows it.
    """

    organisation: Organisation
    triage: TriagePolicy
    templates: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    delivery: DeliveryPolicy = field(default_factory=DeliveryPolicy)
    notifications: NotificationPolicy = field(default_factory=NotificationPolicy)
    knowledge: KnowledgePolicy = field(default_factory=KnowledgePolicy)
    voice: VoicePolicy = field(default_factory=VoicePolicy)
    history: HistoryPolicy = field(default_factory=HistoryPolicy)
    suggestions: SuggestionsPolicy = field(default_factory=SuggestionsPolicy)
    agent: AgentIdentity = field(default_factory=AgentIdentity)
    quick_replies: QuickRepliesPolicy = field(default_factory=QuickRepliesPolicy)
    smoke: SmokeCheck | None = None
    smoke_checks: tuple[SmokeCheck, ...] = ()

    def __post_init__(self) -> None:
        checks = tuple(self.smoke_checks)
        if not checks and self.smoke is not None:
            checks = (self.smoke,)
        object.__setattr__(self, "smoke_checks", checks)
        if self.smoke is None and checks:
            object.__setattr__(self, "smoke", checks[0])
        frozen = {
            name: MappingProxyType(dict(texts)) if isinstance(texts, Mapping) else texts
            for name, texts in dict(self.templates).items()
        }
        object.__setattr__(self, "templates", MappingProxyType(frozen))
        problems = _template_problems(self.templates, self.triage)
        languages = self.triage.languages
        for code in sorted(set(self.delivery.holding) - set(languages)):
            problems.append(f"delivery.holding has text for unconfigured language {code!r}")
        for code in sorted(set(self.delivery.still_waiting) - set(languages)):
            problems.append(f"delivery.still_waiting has text for unconfigured language {code!r}")
        disclosure = self.delivery.disclosure
        for code in sorted(set(disclosure) - set(languages)):
            problems.append(f"delivery.disclosure has text for unconfigured language {code!r}")
        for code, text in sorted(disclosure.items()):
            if AGENT_PLACEHOLDER in text and self.agent.name is None:
                problems.append(
                    f"delivery.disclosure for {code!r} uses {AGENT_PLACEHOLDER} but "
                    "agent.name is not set"
                )
        default = self.triage.default_language
        if disclosure and default not in disclosure:
            problems.append(
                f"delivery.disclosure needs a text for {default!r}, the default language, "
                "so that a reply in a language without its own text still says it"
            )
        for code in sorted(set(self.delivery.links_label) - set(languages)):
            problems.append(f"delivery.links_label has a label for unconfigured language {code!r}")
        for code in sorted(set(self.voice.languages) - set(languages)):
            problems.append(f"voice.languages has a style for unconfigured language {code!r}")
        for code in sorted(set(self.quick_replies.welcome) - set(languages)):
            problems.append(f"quick_replies.welcome has text for unconfigured language {code!r}")
        for button in self.quick_replies.buttons:
            for code in sorted(set(button.words) - set(languages)):
                problems.append(
                    f"quick_replies.buttons[{button.id!r}].words has words for unconfigured "
                    f"language {code!r}"
                )
        if (
            self.history.enabled
            and self.delivery.max_bot_replies_per_conversation > MAX_BACKSTOP_REPLIES
        ):
            problems.append(
                "delivery.max_bot_replies_per_conversation is only a loop backstop when "
                f"history is read: at most {MAX_BACKSTOP_REPLIES}"
            )
        problems.extend(_smoke_problems(self.smoke, self.smoke_checks))
        if problems:
            raise ConfigError(problems)

    def holding_text(self, language: str) -> str | None:
        """The holding message for ``language``, else the default language's, else None."""
        holding = self.delivery.holding
        return holding.get(language) or holding.get(self.triage.default_language)

    def identity_text(self, language: str) -> str:
        """The answer to "are you a bot?" in ``language`` (``en`` or ``vi``).

        The client's own text for that language, else the built-in one naming
        the organisation, else the built-in English.
        """
        own = self.delivery.identity.get(language)
        if own:
            return own
        built_in = IDENTITY_TEXTS.get(language, IDENTITY_TEXTS["en"])
        return built_in.format(organisation=self.organisation.name)

    def disclosure_text(self, language: str) -> str | None:
        """The line saying replies are automated, for ``language``; None when it is off.

        The language's own text, else the default language's.
        """
        disclosure = self.delivery.disclosure
        text = disclosure.get(language) or disclosure.get(self.triage.default_language)
        return self.with_agent_name(text) if text else text

    def with_agent_name(self, text: str) -> str:
        """``text`` with :data:`AGENT_PLACEHOLDER` replaced by the assistant's name."""
        return text.replace(AGENT_PLACEHOLDER, self.agent.name or "")

    def fixed_reply_texts(self) -> frozenset[str]:
        """Every fixed text the service sends in any language: not answers to a question.

        The holding message, the still-waiting note and the identity answer.
        History skips a message that is one of these texts, or a disclosure
        line followed by one (the disclosure line itself is not in this set, or every
        disclosed answer would be skipped), so a hand-off is never read as an
        answer that missed.
        """
        languages = {
            *self.triage.languages,
            *self.delivery.holding,
            *self.delivery.still_waiting,
            *self.delivery.identity,
            *IDENTITY_LANGUAGES,
            *STILL_WAITING_TEXTS,
        }
        found = {
            text
            for language in languages
            for text in (
                self.holding_text(language),
                self.still_waiting_text(language),
                self.identity_text(language),
            )
            if text
        }
        return frozenset(found)

    def still_waiting_text(self, language: str) -> str | None:
        """The still-waiting note for ``language``.

        The client's own text, else the built-in one naming the organisation,
        else the client's holding message for that language (its own words,
        which also say a person will reply), else None.
        """
        own = self.delivery.still_waiting.get(language)
        if own:
            return own
        built_in = STILL_WAITING_TEXTS.get(language)
        if built_in:
            return built_in.format(organisation=self.organisation.name)
        return self.holding_text(language)

    def links_label(self, language: str) -> str:
        """The words before a reply's public links, for ``language``.

        The language's own label, else the default language's, else
        :data:`DEFAULT_LINKS_LABEL`.
        """
        labels = self.delivery.links_label
        return (
            labels.get(language) or labels.get(self.triage.default_language) or DEFAULT_LINKS_LABEL
        )

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any], source: str = "configuration") -> ClientConfig:
        """Build and validate from parsed TOML or YAML. Raises :class:`ConfigError`."""
        reader = _Reader(source)
        config = reader.client(migrate_retired_settings(data))
        if reader.problems or config is None:
            raise ConfigError(reader.problems, source)
        return config


def migrate_retired_settings(data: Mapping[str, Any] | object) -> dict[str, Any]:
    """``data`` with the three retired settings rewritten as what they meant.

    Three settings held a reply for a person's approval by rule; a person now
    presses Draft a reply instead, and each one an existing client set becomes
    a topic, a price rule or a language a person handles:

    - ``delivery.approval_categories``: each named topic stops being
      auto-answered, so its messages go to a person.
    - ``triage.prices = "draft_for_approval"``: becomes ``always_hand_off``. It no longer holds a
      reply that states a price, another case to check before deploying.
    - ``delivery.auto_languages``: every language of ``triage.languages`` it
      does not name joins ``triage.person_languages``. A file that never had
      the key is a current file, whose languages are all answered, though
      before it signed off none: check for such clients before deploying.

    The retired keys are removed, so the result is the form the console
    shows and saves; applied again it changes nothing. A value of the wrong
    shape is left in place, for the reader to report.
    """
    if not isinstance(data, Mapping):
        # Not a table at all: the reader reports it.
        return cast("dict[str, Any]", data)
    out: dict[str, Any] = copy.deepcopy(dict(data))
    delivery = out.get("delivery")
    triage = out.get("triage")
    if not isinstance(triage, dict):
        triage = {}
    if triage.get("prices") == "draft_for_approval":
        triage["prices"] = "always_hand_off"
    if not isinstance(delivery, dict):
        return out
    held = delivery.get("approval_categories")
    if isinstance(held, list) and all(isinstance(name, str) for name in held):
        del delivery["approval_categories"]
        categories = triage.get("categories")
        for rule in categories if isinstance(categories, list) else ():
            if isinstance(rule, dict) and rule.get("name") in held:
                rule.pop("auto_answer", None)
    signed_off = delivery.get("auto_languages")
    languages = triage.get("languages")
    if (
        isinstance(signed_off, list)
        and all(isinstance(code, str) for code in signed_off)
        and isinstance(languages, Mapping)
    ):
        del delivery["auto_languages"]
        people = triage.get("person_languages", [])
        if isinstance(people, list):
            joined = [code for code in languages if code not in signed_off and code not in people]
            if joined:
                triage["person_languages"] = [*people, *joined]
    return out


def _smoke_problems(first: SmokeCheck | None, checks: tuple[SmokeCheck, ...]) -> list[str]:
    """What is wrong with a client's known questions, taken together."""
    problems = []
    if first is not None and checks and first != checks[0]:
        problems.append("smoke must be the first of smoke_checks")
    if len(checks) > MAX_SMOKE_QUESTIONS:
        problems.append(
            f"smoke names {len(checks)} questions; at most {MAX_SMOKE_QUESTIONS}, "
            "since each is one more conversation on every channel"
        )
    seen: set[str] = set()
    for check in checks:
        key = " ".join(check.question.casefold().split())
        if key in seen:
            problems.append(f"smoke names the question {check.question!r} twice")
        seen.add(key)
    return problems


def load_config(path: str | Path) -> ClientConfig:
    """Read a ``.toml``, ``.yaml`` or ``.yml`` file into a :class:`ClientConfig`."""
    source = Path(path)
    if not source.is_file():
        raise ConfigError([f"no configuration file at {source.name}"], source.name)
    return ClientConfig.from_mapping(_parse_file(source), source.name)


def read_config_mapping(path: str | Path) -> Mapping[str, Any]:
    """The parsed content of a client file, as :meth:`ClientConfig.from_mapping` reads it.

    Raises :class:`ConfigError` for a file that is missing or is not TOML or YAML.
    """
    source = Path(path)
    if not source.is_file():
        raise ConfigError([f"no configuration file at {source.name}"], source.name)
    return _parse_file(source)


def load_voice(path: str | Path) -> VoicePolicy:
    """Read a ``.toml``, ``.yaml`` or ``.yml`` file holding only a ``[voice]`` table.

    The table is written as in a client configuration, so a voice tried out
    with ``python -m inbox_core.evals groundedness --voice`` can be copied
    into one unchanged. Raises :class:`ConfigError`.
    """
    source = Path(path)
    if not source.is_file():
        raise ConfigError([f"no voice file at {source.name}"], source.name)
    data = _parse_file(source)
    reader = _Reader(source.name)
    root = reader.table(data, "the voice file", ("voice",))
    if root is not None and "voice" not in root:
        raise ConfigError([f"{source.name} has no [voice] table"], source.name)
    voice = reader.voice(root.get("voice")) if root is not None else None
    if reader.problems or voice is None:
        raise ConfigError(reader.problems, source.name)
    return voice


def _parse_file(source: Path) -> Mapping[str, Any]:
    text = source.read_text(encoding="utf-8")
    suffix = source.suffix.lower()
    if suffix == ".toml":
        try:
            return tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError([f"not valid TOML: {exc}"], source.name) from None
    if suffix in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError:
            raise ConfigError(
                ["YAML needs the optional extra: pip install 'inbox-core[yaml]'"], source.name
            ) from None
        try:
            loaded = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise ConfigError([f"not valid YAML: {exc}"], source.name) from None
        if not isinstance(loaded, Mapping):
            raise ConfigError(["the file must contain a mapping at the top level"], source.name)
        return cast("Mapping[str, Any]", loaded)
    raise ConfigError([f"unsupported file type {suffix!r}; use .toml, .yaml or .yml"], source.name)


class _Reader:
    """Strict reading of parsed data: unknown keys and wrong types are problems."""

    def __init__(self, source: str) -> None:
        self.source = source
        self.problems: list[str] = []

    def table(self, data: object, where: str, allowed: Iterable[str]) -> Mapping[str, Any] | None:
        if not isinstance(data, Mapping):
            self.problems.append(f"{where} must be a table")
            return None
        unknown = sorted(set(data) - set(allowed))
        for key in unknown:
            self.problems.append(f"{where}: unknown key {key!r}")
        return cast("Mapping[str, Any]", data)

    def client(self, data: Mapping[str, Any]) -> ClientConfig | None:
        sections = (
            "organisation",
            "triage",
            "templates",
            "delivery",
            "notifications",
            "knowledge",
            "voice",
            "history",
            "suggestions",
            "agent",
            "quick_replies",
            "smoke",
        )
        root = self.table(data, "the configuration", sections)
        if root is None:
            return None
        organisation = self.organisation(root.get("organisation"))
        triage = self.triage(root.get("triage"))
        delivery = self.delivery(root.get("delivery", {}))
        notifications = self.notifications(root.get("notifications", {}))
        knowledge = self.knowledge(root.get("knowledge", {}))
        voice = self.voice(root.get("voice", {}))
        history = self.history(root.get("history", {}))
        suggestions = self.suggestions(root.get("suggestions", {}))
        agent = self.agent(root.get("agent", {}))
        quick_replies = self.quick_replies(root.get("quick_replies", {}))
        smoke = self.smoke(root["smoke"]) if "smoke" in root else None
        templates = root.get("templates", {})
        if not isinstance(templates, Mapping):
            self.problems.append("templates must be a table of template tables")
            return None
        if (
            organisation is None
            or triage is None
            or delivery is None
            or notifications is None
            or knowledge is None
            or voice is None
            or history is None
            or suggestions is None
            or agent is None
            or quick_replies is None
            or ("smoke" in root and smoke is None)
        ):
            return None
        return self._build(
            lambda: ClientConfig(
                organisation=organisation,
                triage=triage,
                templates=templates,
                delivery=delivery,
                notifications=notifications,
                knowledge=knowledge,
                voice=voice,
                history=history,
                suggestions=suggestions,
                agent=agent,
                quick_replies=quick_replies,
                smoke_checks=smoke or (),
            )
        )

    def quick_replies(self, data: object) -> QuickRepliesPolicy | None:
        """The [quick_replies] table: ``welcome`` text by language and [[quick_replies.buttons]]."""
        table = self.table(data, "quick_replies", ("welcome", "buttons"))
        if table is None:
            return None
        raw = table.get("buttons", [])
        if not isinstance(raw, list):
            self.problems.append("quick_replies.buttons must be a list of tables")
            return None
        keys = ("id", "words", "entry", "phrases", "next", "in_welcome")
        buttons: list[QuickButton] = []
        for number, item in enumerate(raw, start=1):
            found = self.table(item, f"quick_replies.buttons[{number}]", keys)
            if found is None:
                return None
            known = {key: value for key, value in found.items() if key in keys}
            button = self._build(lambda known=known: QuickButton(**known))  # type: ignore[misc]
            if button is None:
                return None
            buttons.append(button)
        return self._build(
            lambda: QuickRepliesPolicy(welcome=table.get("welcome", {}), buttons=tuple(buttons))
        )

    def smoke(self, data: object) -> tuple[SmokeCheck, ...] | None:
        """The [smoke] table's questions: its own ``question``, then each [[smoke.questions]]."""
        table = self.table(data, "smoke", ("question", "answer_contains", "questions"))
        if table is None:
            return None
        entries: list[tuple[str, object]] = []
        if "question" in table or "answer_contains" in table or "questions" not in table:
            entries.append(("smoke", table))
        if "questions" in table:
            listed = table["questions"]
            if not isinstance(listed, list) or not listed:
                self.problems.append("smoke.questions must be a list of at least one table")
                return None
            entries.extend((f"smoke.questions[{n}]", item) for n, item in enumerate(listed, 1))
        checks: list[SmokeCheck] = []
        for where, item in entries:
            check = self.smoke_check(item, where)
            if check is not None:
                checks.append(check)
        return tuple(checks) if len(checks) == len(entries) else None

    def smoke_check(self, data: object, where: str) -> SmokeCheck | None:
        """One known question; ``where`` names it in a problem."""
        allowed = ("question", "answer_contains")
        table = (
            data
            if where == "smoke" and isinstance(data, Mapping)
            else self.table(data, where, allowed)
        )
        if table is None:
            return None
        phrases = self.strings(table.get("answer_contains", []), f"{where}.answer_contains")
        if phrases is None:
            return None
        try:
            return SmokeCheck(question=table.get("question", ""), answer_contains=phrases)
        except ConfigError as exc:
            self.problems.extend(
                problem.replace("smoke.", f"{where}.", 1) for problem in exc.problems
            )
            return None

    def voice(self, data: object) -> VoicePolicy | None:
        table = self.table(data, "voice", (*_VOICE_KEYS, "languages"))
        if table is None:
            return None
        style = VoiceStyle(**{key: table[key] for key in _VOICE_KEYS if key in table})
        raw = table.get("languages", {})
        if not isinstance(raw, Mapping):
            self.problems.append("voice.languages must be a table of language tables")
            return None
        languages: dict[str, VoiceStyle] = {}
        for code, entry in raw.items():
            where = f"voice.languages.{code}"
            if not isinstance(entry, Mapping):
                self.problems.append(f"{where} must be a table")
                continue
            found = self.table(entry, where, _VOICE_KEYS)
            if found is not None:
                languages[code] = VoiceStyle(
                    **{key: found[key] for key in _VOICE_KEYS if key in found}
                )
        return self._build(lambda: VoicePolicy(style=style, languages=languages))

    def strings(self, data: object, where: str) -> tuple[str, ...] | None:
        if not isinstance(data, list) or not all(isinstance(item, str) for item in data):
            self.problems.append(f"{where} must be a list of strings")
            return None
        return tuple(data)

    def knowledge(self, data: object) -> KnowledgePolicy | None:
        table = self.table(
            data,
            "knowledge",
            (
                "sources",
                "phone_regions",
                "allow",
                "deny",
                "min_score",
                "answering",
                "whole_max_tokens",
            ),
        )
        if table is None:
            return None
        raw_sources = table.get("sources", [])
        if not isinstance(raw_sources, list):
            self.problems.append("knowledge.sources must be a list of tables")
            return None
        sources = [self.knowledge_source(entry, index) for index, entry in enumerate(raw_sources)]
        lists = {
            name: self.strings(table[name], f"knowledge.{name}")
            for name in ("phone_regions", "allow", "deny")
            if name in table
        }
        if any(source is None for source in sources) or any(v is None for v in lists.values()):
            return None
        return self._build(
            lambda: KnowledgePolicy(
                sources=tuple(source for source in sources if source is not None),
                min_score=table.get("min_score"),
                answering=table.get("answering", "retrieval"),
                whole_max_tokens=table.get("whole_max_tokens", DEFAULT_WHOLE_MAX_TOKENS),
                **cast("dict[str, Any]", lists),
            )
        )

    def knowledge_source(self, data: object, index: int) -> KnowledgeSource | None:
        where = f"knowledge.sources[{index}]"
        kind = data.get("type") if isinstance(data, Mapping) else None
        if isinstance(kind, str) and kind in _SOURCE_OPTIONS:
            table = self.table(data, f"{where} ({kind})", ("id", "type", *_SOURCE_OPTIONS[kind]))
        else:
            # An unknown type is reported once, by the source itself.
            every = {option for options in _SOURCE_OPTIONS.values() for option in options}
            table = self.table(data, where, ("id", "type", *every))
        if table is None:
            return None
        values: dict[str, Any] = dict(table)
        for name in ("include", "exclude", "exclude_sections", "keep_words"):
            if name in values:
                found = self.strings(values[name], f"{where}.{name}")
                if found is None:
                    return None
                values[name] = found
        values.setdefault("id", "")
        values.setdefault("type", "")
        allowed = {f.name for f in dataclasses.fields(KnowledgeSource)}
        return self._build(
            lambda: KnowledgeSource(**{k: v for k, v in values.items() if k in allowed})
        )

    def notifications(self, data: object) -> NotificationPolicy | None:
        allowed = ("urls", "events", "remind_after_minutes", "quiet_hours", "link")
        table = self.table(data, "notifications", allowed)
        if table is None:
            return None
        urls = table.get("urls", [])
        if not isinstance(urls, list):
            self.problems.append("notifications.urls must be a list of Apprise URLs")
            return None
        if table and not urls:
            self.problems.append("notifications needs at least one url in urls")
            return None
        # Refused here, where settings are read (a file, a stored version, a console draft), and
        # not in NotificationPolicy: the operator's own ${INBOX_CORE_ALERT_URL} is added to a
        # built policy in code (inbox_core.alerts.with_operator_alerts).
        for index, url in enumerate(urls):
            names = _PLACEHOLDER.findall(url) if isinstance(url, str) else []
            for name in dict.fromkeys(names):
                if _SERVICE_VARIABLE.match(name):
                    self.problems.append(
                        f"notifications.urls[{index}] reads {name}, one of the service's own "
                        "variables (INBOX_CORE_* and CHATWOOT_*); name a secret of its own, "
                        "such as ${TEAM_CHAT_URL}"
                    )
        events = table.get("events", sorted(DEFAULT_NOTIFY_EVENTS))
        if not isinstance(events, list) or not all(isinstance(e, str) for e in events):
            self.problems.append("notifications.events must be a list of event names")
            return None
        quiet: QuietHours | None = None
        raw_quiet = table.get("quiet_hours")
        if raw_quiet is not None:
            hours = self.table(raw_quiet, "notifications.quiet_hours", ("start", "end"))
            if hours is None:
                return None
            built = self._build(lambda: QuietHours(hours.get("start", ""), hours.get("end", "")))
            if built is None:
                return None
            quiet = built
        return self._build(
            lambda: NotificationPolicy(
                urls=tuple(urls),
                events=frozenset(events),
                remind_after_minutes=table.get("remind_after_minutes"),
                quiet_hours=quiet,
                link=table.get("link", ""),
            )
        )

    def delivery(self, data: object) -> DeliveryPolicy | None:
        allowed = (
            "mode",
            "daily_send_cap",
            "per_sender_daily_cap",
            "max_bot_replies_per_conversation",
            "timezone",
            "holding",
            "show_sources",
            "links_label",
            "reengage_after_hours",
            "still_waiting",
            "identity",
            "disclosure",
            "disclosure_after_hours",
            "channels",
            "inboxes",
        )
        table = self.table(data, "delivery", allowed)
        if table is None:
            return None
        values: dict[str, Any] = {key: value for key, value in table.items() if key in allowed}
        mode = values.get("mode", "off")
        if mode not in {m.value for m in DeliveryMode}:
            self.problems.append("delivery.mode must be one of off, draft, auto")
            return None
        values["mode"] = DeliveryMode(mode)
        for name in ("channels", "inboxes"):
            found = self.mode_table(values.get(name, {}), f"delivery.{name}")
            if found is None:
                return None
            values[name] = found
        if not isinstance(values.get("holding", {}), Mapping):
            self.problems.append("delivery.holding must be a table of language = text")
            return None
        if not isinstance(values.get("links_label", {}), Mapping):
            self.problems.append("delivery.links_label must be a table of language = label")
            return None
        for name in ("still_waiting", "identity", "disclosure"):
            if not isinstance(values.get(name, {}), Mapping):
                self.problems.append(f"delivery.{name} must be a table of language = text")
                return None
        return self._build(lambda: DeliveryPolicy(**values))

    def agent(self, data: object) -> AgentIdentity | None:
        table = self.table(data, "agent", ("name", "icon"))
        if table is None:
            return None
        return self._build(lambda: AgentIdentity(name=table.get("name"), icon=table.get("icon")))

    def history(self, data: object) -> HistoryPolicy | None:
        table = self.table(data, "history", ("turns", "max_chars"))
        if table is None:
            return None
        return self._build(lambda: HistoryPolicy(**dict(table)))

    def suggestions(self, data: object) -> SuggestionsPolicy | None:
        table = self.table(data, "suggestions", ("enabled", "confirmed_by", "confirmed_at"))
        if table is None:
            return None
        return self._build(lambda: SuggestionsPolicy(**dict(table)))

    def mode_table(self, data: object, where: str) -> dict[str, DeliveryMode] | None:
        """A table of key = mode; whether each key names a channel or inbox is checked later."""
        if not isinstance(data, Mapping):
            self.problems.append(f"{where} must be a table of name = mode")
            return None
        modes: dict[str, DeliveryMode] = {}
        for key, mode in data.items():
            if mode not in {m.value for m in DeliveryMode}:
                self.problems.append(f"{where}.{key} must be one of off, draft, auto")
                return None
            modes[str(key)] = DeliveryMode(mode)
        return modes

    def organisation(self, data: object) -> Organisation | None:
        table = self.table(data, "organisation", ("name", "summary"))
        if table is None:
            return None
        return self._build(
            lambda: Organisation(name=table.get("name", ""), summary=table.get("summary", ""))
        )

    def triage(self, data: object) -> TriagePolicy | None:
        allowed = (
            "categories",
            "languages",
            "confidence_threshold",
            "fallback_category",
            "prices",
            "person_languages",
            "published_money_topics",
        )
        table = self.table(data, "triage", allowed)
        if table is None:
            return None
        raw_categories = table.get("categories")
        if not isinstance(raw_categories, list):
            self.problems.append("triage.categories must be a list of tables")
            return None
        rules = [self.rule(entry, index) for index, entry in enumerate(raw_categories)]
        languages = table.get("languages", {})
        if not isinstance(languages, Mapping):
            self.problems.append("triage.languages must be a table of code = name")
            return None
        people = table.get("person_languages", [])
        if not isinstance(people, list) or not all(isinstance(c, str) for c in people):
            self.problems.append("triage.person_languages must be a list of language codes")
            return None
        topics = table.get("published_money_topics", [])
        if not isinstance(topics, list):
            self.problems.append("triage.published_money_topics must be a list of strings")
            return None
        if any(rule is None for rule in rules):
            return None
        return self._build(
            lambda: TriagePolicy(
                categories=tuple(rule for rule in rules if rule is not None),
                languages=languages,
                confidence_threshold=table.get("confidence_threshold"),
                fallback_category=table.get("fallback_category", ""),
                prices=table.get("prices", "always_hand_off"),
                person_languages=tuple(people),
                published_money_topics=tuple(topics),
            )
        )

    def rule(self, data: object, index: int) -> CategoryRule | None:
        where = f"triage.categories[{index}]"
        table = self.table(data, where, ("name", "description", "auto_answer", "escalates_to"))
        if table is None:
            return None
        auto = table.get("auto_answer", False)
        if not isinstance(auto, bool):
            self.problems.append(f"{where}: auto_answer must be true or false")
            return None
        return CategoryRule(
            name=table.get("name", ""),
            description=table.get("description", ""),
            auto_answer=auto,
            escalates_to=table.get("escalates_to", "needs_admin"),
        )

    def _build[T](self, factory: Callable[[], T]) -> T | None:
        try:
            return factory()
        except ConfigError as exc:
            self.problems.extend(exc.problems)
            return None
