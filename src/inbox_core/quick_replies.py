"""Quick replies: a tap or a matching message is answered from one knowledge entry, in code.

A client lists buttons in ``[quick_replies]`` (:class:`inbox_core.config.QuickRepliesPolicy`):
words per language, the id of the knowledge entry each answers from, listed phrases and up to
three next buttons. Settings hold no answer text. A fact is written once, in the knowledge, and
an entry may carry a short ``Reply:`` per language that only a tap sends
(:meth:`inbox_core.knowledge.KnowledgeEntry.reply`), checked against the entry's own text
(:func:`inbox_core.knowledge.replies.reply_problems`) every time it is sent. A visitor whose
language has no reply gets an answer from that one entry alone, written by the model, with the
classifier skipped. A removed or expired entry hides its button.

:class:`QuickReplies` is what :class:`inbox_core.pipeline.Pipeline` asks, right after the
identity question, whether a message is one of these:

- a website tap, which Chatwoot reports as a signed ``message_updated`` event for a menu this
  service posted (:class:`Tap`, read by the Chatwoot service from the stored :class:`Offer`);
- a message that is only an offered button's words, or only a phrase the client listed for it;
- on Instagram and Zalo, which draw no buttons, a bare number answering the numbered menu;
- a message that is only a greeting, which gets the welcome menu when none was offered lately.

Anything else takes the normal path. Messenger and WhatsApp draw the buttons and send a tap back
as the button's words, so a tap there is the second kind. Email gets no menu.

Nothing here reads or keeps what a visitor wrote beyond what the match needs, in memory.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal, Protocol

from inbox_core.config import PERSON_BUTTON, ClientConfig, QuickButton, fold_words
from inbox_core.handlers import Generator, GroundedAnswer, Handler
from inbox_core.knowledge import KnowledgeEntry, Passage
from inbox_core.knowledge.replies import reply_problems
from inbox_core.messages import ChannelExtension, IncomingMessage
from inbox_core.store import QUICK_REPLY_KIND

__all__ = [
    "BUTTON_CHANNELS",
    "NUMBERED_CHANNELS",
    "QUICK_REPLY",
    "Match",
    "MenuOffer",
    "Offer",
    "OfferStore",
    "Plan",
    "QuickReplies",
    "Tap",
    "is_greeting",
    "item_value",
    "language_of",
]

QUICK_REPLY = QUICK_REPLY_KIND
"""The handler, category, classifier and reply kind recorded for a quick reply."""

BUTTON_CHANNELS = frozenset({"web_widget", "messenger", "whatsapp"})
"""Channel kinds whose visitors see real buttons: Chatwoot draws an ``input_select`` message."""

NUMBERED_CHANNELS = frozenset({"instagram", "zalo"})
"""Channel kinds that drop buttons: the menu is numbered lines, and a bare number is a tap."""

OFFER_WINDOW = timedelta(hours=24)
"""How long a menu stays the latest offer: for a bare number, and before a greeting repeats it."""

MENU_BODY_LIMIT = 1024
"""The most characters of text that travel with buttons: WhatsApp's body limit."""

CHOOSE: Mapping[str, str] = {"en": "Choose one:", "vi": "Bạn chọn một mục nhé:"}
"""Over a menu that follows an answer, or sent alone after an answer too long to carry it."""

NUMBER_HINT: Mapping[str, str] = {
    "en": "Reply with a number.",
    "vi": "Trả lời bằng một số.",
}
"""After a numbered menu."""

WELCOME: Mapping[str, str] = {
    "en": "Hi! What can I help you with?",
    "vi": "Xin chào! Mình có thể giúp gì cho bạn?",
}
"""Over the welcome menu when the client wrote no welcome text for the language."""

_GREETING_WORDS = frozenset(
    {
        "hi", "hello", "hey", "hiya", "yo", "alo", "chao", "xin", "ban", "oi", "ad", "admin",
        "shop", "em", "anh", "chi", "good", "morning", "afternoon", "evening", "there", "all",
        "team", "greetings", "howdy", "hola", "sup",
    }
)  # fmt: skip
_OPENERS: Mapping[str, str] = {
    "hi": "en", "hello": "en", "hey": "en", "hiya": "en", "howdy": "en", "greetings": "en",
    "yo": "en", "sup": "en", "hola": "es", "alo": "vi", "chao": "vi", "oi": "vi",
}  # fmt: skip
"""The words that open a greeting, with the language each is written in. A message of only
filler words, such as "all good" or "thanks team", is not a greeting without one."""
_OPENING_PAIRS: Mapping[tuple[str, str], str] = {
    ("good", "morning"): "en", ("good", "afternoon"): "en", ("good", "evening"): "en",
}  # fmt: skip
"""Two-word openers, which "good" alone is not."""
_VIETNAMESE = re.compile(
    r"[ăâđêôơưàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợùúủũụừứửữựỳýỷỹỵ]", re.I
)
_MENU_SUFFIX = re.compile(
    r"\n\n1\. (?:(?!\n\n).)*(?:" + "|".join(re.escape(h) for h in NUMBER_HINT.values()) + r")\s*\Z",
    re.DOTALL,
)
_MAX_GREETING_WORDS = 5
_NUMBER = re.compile(r"\d{1,2}")


@dataclass(frozen=True)
class Tap(ChannelExtension):
    """A website tap: which button, and the language of the menu it was offered in."""

    button_id: str
    language: str
    offer_ref: str


@dataclass(frozen=True)
class MenuOffer(ChannelExtension):
    """Buttons to send with a reply: ``(value, words)`` pairs, in order.

    ``prompt`` is the short text a menu carries alone when the reply's own text is too long to
    travel with buttons.
    """

    items: tuple[tuple[str, str], ...]
    prompt: str = ""


@dataclass(frozen=True)
class Offer:
    """A menu this service posted: what it showed and under which settings version.

    ``items`` are ``(button id, words)``; the words are the client's public text.
    A second value Chatwoot accepts for the same menu is not answered again: the tap's message id
    is ``<menu message id>:tap``, which the pipeline has already handled.
    """

    provider_ref: str
    conversation_id: int
    version: int
    items: tuple[tuple[str, str], ...]
    language: str
    created_at: datetime


class OfferStore(Protocol):
    """Where the menus a conversation was offered are kept."""

    def record_offer(
        self,
        provider_ref: str,
        conversation_id: int,
        version: int,
        items: tuple[tuple[str, str], ...],
        language: str,
    ) -> None:
        """Keep an offer, by the id of the message that carried it."""
        ...

    def offer_by_ref(self, provider_ref: str) -> Offer | None:
        """The offer carried by this message, if this service made one."""
        ...

    def latest_offer(self, conversation_id: int) -> Offer | None:
        """The conversation's newest offer, if any."""
        ...


def item_value(version: int, button_id: str) -> str:
    """The value a button carries in a menu: the settings version and the button's id."""
    return f"v{version}:{button_id}"


def is_greeting(text: str) -> bool:
    """Whether ``text`` is only a greeting: opener words with at most a few filler words."""
    words = fold_words(text).split()
    return (
        0 < len(words) <= _MAX_GREETING_WORDS
        and all(w in _GREETING_WORDS for w in words)
        and _opener_language(words) is not None
    )


def _opener_language(words: Sequence[str]) -> str | None:
    """The language of the first opener among ``words``, a word or a pair, else None."""
    for i, word in enumerate(words):
        if word in _OPENERS:
            return _OPENERS[word]
        if (word, *words[i + 1 : i + 2]) in _OPENING_PAIRS:
            return _OPENING_PAIRS[(word, words[i + 1])]
    return None


def language_of(text: str, default: str, languages: Sequence[str]) -> str:
    """The language of ``text`` among ``languages``, else ``default``.

    Vietnamese is known by its letters, other languages by a greeting opener such as "hola".
    """
    found = (
        "vi" if _VIETNAMESE.search(text) else _opener_language(fold_words(text).split()) or default
    )
    return found if found in languages else default


@dataclass(frozen=True)
class Match:
    """What a message matched: ``kind``, the button (None for a greeting), its language."""

    kind: Literal["tap", "words", "phrase", "number", "greeting"]
    button: QuickButton | None
    language: str


@dataclass(frozen=True)
class Plan:
    """What to send for a match.

    ``text`` is the fixed text, or None when the model must answer from ``entry`` alone.
    ``menu`` is the buttons to offer with it. ``hand_off`` is "Talk to a person".
    """

    match: Match
    language: str
    text: str | None
    entry: KnowledgeEntry | None
    menu: tuple[QuickButton, ...]
    hand_off: bool = False


class _OneEntry:
    """A retriever that finds one entry whatever is asked."""

    def __init__(self, entry: KnowledgeEntry) -> None:
        self._entry = entry

    def search(self, query: str, *, limit: int) -> list[Passage]:
        return [Passage(self._entry, 1.0, True)]


class QuickReplies:
    """Matching, planning and recording of quick replies, for one pipeline.

    ``entries`` returns the knowledge as it is now, by id; ``version`` the settings version this
    process runs, which a menu's values name. ``generator`` gives the model that writes the
    answer from one entry when it has no reply in the visitor's language, or None; without one
    such a button hands off.
    """

    def __init__(
        self,
        *,
        store: OfferStore,
        entries: Callable[[], Mapping[str, KnowledgeEntry]],
        version: Callable[[], int] = lambda: 0,
        generator: Callable[[], Generator | None] = lambda: None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.store = store
        self.entries = entries
        self.version = version
        self.generator = generator
        self.clock = clock

    def _today(self, config: ClientConfig) -> date:
        return self.clock().astimezone(config.delivery.zone).date()

    # ---- what is shown ----------------------------------------------------

    def visible(
        self, config: ClientConfig, buttons: Sequence[QuickButton]
    ) -> tuple[QuickButton, ...]:
        """The buttons whose entry is there and current; others are hidden."""
        found = self.entries()
        today = self._today(config)
        return tuple(
            b
            for b in buttons
            if b.id == PERSON_BUTTON
            or ((e := found.get(b.entry)) is not None and e.is_current(today))
        )

    def _menu(
        self, config: ClientConfig, buttons: Sequence[QuickButton]
    ) -> tuple[QuickButton, ...]:
        shown = self.visible(config, buttons)
        return shown if any(b.id != PERSON_BUTTON for b in shown) else ()

    def welcome_menu(self, config: ClientConfig) -> tuple[QuickButton, ...]:
        """The visible buttons of the welcome menu; empty when none but "Talk to a person" is."""
        return self._menu(config, config.quick_replies.welcome_menu())

    def fixed_texts(self, config: ClientConfig) -> frozenset[str]:
        """Every text a quick reply sends as it is, which history skips: none answers a question."""
        policy = config.quick_replies
        if not policy.enabled:
            return frozenset()
        found: set[str] = {*CHOOSE.values(), *NUMBER_HINT.values(), *WELCOME.values()}
        found.update(policy.welcome.values())
        for entry in self.entries().values():
            found.update(reply for _, reply in entry.replies)
        return frozenset(" ".join(text.split()) for text in found)

    @staticmethod
    def without_menu(text: str) -> str:
        """``text`` without the numbered menu lines a quick reply adds on Instagram and Zalo."""
        return _MENU_SUFFIX.sub("", text)

    # ---- matching ---------------------------------------------------------

    def match(
        self, message: IncomingMessage, config: ClientConfig, conversation_id: int
    ) -> Match | None:
        """What ``message`` is as a quick reply, or None to take the normal path."""
        policy = config.quick_replies
        if not policy.enabled:
            return None
        default = config.triage.default_language
        languages = tuple(config.triage.languages)
        tap = message.extension_as(Tap)
        if tap is not None:
            button = policy.button(tap.button_id)
            if button is not None and self.visible(config, (button,)):
                return Match("tap", button, tap.language)
            return None
        if message.attachments or not message.text.strip():
            return None
        typed = fold_words(message.text)
        if not typed:
            return None
        if message.channel_kind in NUMBERED_CHANNELS and _NUMBER.fullmatch(typed):
            return self._by_number(int(typed), config, conversation_id)
        hits = self.visible(config, policy.all_buttons())
        for button in hits:
            for code, words in button.words.items():
                if fold_words(words) == typed:
                    return Match("words", button, code)
        for button in hits:
            for phrase in button.phrases:
                if fold_words(phrase) == typed:
                    return Match("phrase", button, language_of(phrase, default, languages))
        if is_greeting(message.text) and self.welcome_menu(config) and self._menus_here(message):
            latest = self.store.latest_offer(conversation_id)
            if latest is None or self.clock() - _aware(latest.created_at) > OFFER_WINDOW:
                return Match("greeting", None, language_of(message.text, default, languages))
        return None

    def _by_number(self, number: int, config: ClientConfig, conversation_id: int) -> Match | None:
        offer = self.store.latest_offer(conversation_id)
        if offer is None or self.clock() - _aware(offer.created_at) > OFFER_WINDOW:
            return None
        if not 1 <= number <= len(offer.items):
            return None
        button = config.quick_replies.button(offer.items[number - 1][0])
        if button is None or not self.visible(config, (button,)):
            return None
        return Match("number", button, offer.language)

    @staticmethod
    def _menus_here(message: IncomingMessage) -> bool:
        return message.channel_kind in BUTTON_CHANNELS | NUMBERED_CHANNELS

    # ---- what to send -----------------------------------------------------

    def plan(self, match: Match, config: ClientConfig) -> Plan:
        """The reply for ``match``: fixed text, or the entry to answer from, and the next menu."""
        policy = config.quick_replies
        default = config.triage.default_language
        language = match.language if match.language in config.triage.languages else default
        button = match.button
        if button is None:
            text = policy.welcome_text(language, default) or WELCOME.get(language, WELCOME["en"])
            return Plan(match, language, text, None, self.welcome_menu(config))
        if button.id == PERSON_BUTTON:
            return Plan(match, language, None, None, (), hand_off=True)
        entry = self.entries().get(button.entry)
        if entry is None:
            return Plan(match, language, None, None, (), hand_off=True)
        reply = entry.reply(language)
        if reply is not None and reply_problems(entry, language, config.knowledge):
            reply = None
        menu = self._menu(config, policy.menu_after(button))
        return Plan(match, language, reply, entry, menu)

    def one_entry_handler(self, entry: KnowledgeEntry) -> Handler | None:
        """A handler that answers from ``entry`` alone, or None without a generator."""
        generator = self.generator()
        if generator is None:
            return None
        return GroundedAnswer(_OneEntry(entry), generator, min_score=0.0, limit=1, name=QUICK_REPLY)

    def compose(
        self, plan: Plan, text: str, config: ClientConfig, channel_kind: str
    ) -> tuple[str, MenuOffer | None, tuple[QuickButton, ...]]:
        """``text`` with the plan's menu as the channel draws it.

        Returns the text to send, the buttons to send with it (website chat, Messenger and
        WhatsApp), and the menu that was offered, to keep. Numbered lines are appended on
        Instagram and Zalo; email and other channels get no menu.
        """
        menu = plan.menu
        default = config.triage.default_language
        language = plan.language
        if not menu:
            return text, None, ()
        if channel_kind in NUMBERED_CHANNELS:
            lines = "\n".join(f"{n}. {b.label(language, default)}" for n, b in enumerate(menu, 1))
            hint = NUMBER_HINT.get(language, NUMBER_HINT["en"])
            return f"{text}\n\n{lines}\n{hint}", None, menu
        if channel_kind in BUTTON_CHANNELS:
            version = self.version()
            items = tuple((item_value(version, b.id), b.label(language, default)) for b in menu)
            prompt = CHOOSE.get(language, CHOOSE["en"])
            return text, MenuOffer(items, prompt), menu
        return text, None, ()

    def keep(
        self,
        provider_ref: str | None,
        conversation_id: int,
        plan: Plan,
        menu: Sequence[QuickButton],
        config: ClientConfig,
    ) -> None:
        """Remember the menu that was sent, by the message that carried it."""
        if provider_ref is None or not menu:
            return
        default = config.triage.default_language
        items = tuple((b.id, b.label(plan.language, default)) for b in menu)
        self.store.record_offer(provider_ref, conversation_id, self.version(), items, plan.language)

    def tap_of(self, offer: Offer, values: Sequence[str]) -> Tap | None:
        """The tap a submitted value makes, or None: the first value this menu offered.

        Chatwoot accepts any value from the visitor's side and a replacement, so only a value the
        menu carried counts, and only its first.
        """
        offered = {item_value(offer.version, button_id): button_id for button_id, _ in offer.items}
        for value in values:
            if value in offered:
                return Tap(offered[value], offer.language, offer.provider_ref)
        return None


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
