"""Knowledge entries, the retriever protocol, and a small in-memory retriever.

:class:`InMemoryRetriever` is BM25 over the entries' titles, keywords and
text, with no embeddings and no network. It is for tests, demos and small
knowledge bases; a deployment with a vector store implements :class:`Retriever`
over it instead.

Scores are BM25 units, not probabilities. A score of zero means no query term
appears in the entry, and such entries are never returned.

A query that is exactly an entry's title or one of its keywords is a phrase
match (:attr:`Passage.phrase_match`), whatever its score: "How can I
volunteer?" names the entry that lists "how can I volunteer" even when
"volunteer" is in every entry and so weighs almost nothing in BM25.

:class:`WholeKnowledge` is the other way to answer: every entry, whatever the
question, for a knowledge base small enough to send whole
(``knowledge.answering = "whole"``).

Matching ignores case and accents: "Lớp học", "lop hoc" and "LOP HOC" are the
same words, so a visitor who types Vietnamese, Spanish or French without
diacritics still finds the entry.

``python -m inbox_core.knowledge sync`` builds a knowledge file from the
sources a client configures (:mod:`inbox_core.knowledge.sync`).
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Protocol, runtime_checkable
from urllib.parse import urlsplit

__all__ = [
    "ABOUT_WORDS",
    "DEFAULT_STOPWORDS",
    "FILLER_WORDS",
    "MAX_URL_LENGTH",
    "WHOLE_LIMIT",
    "InMemoryRetriever",
    "KnowledgeEntry",
    "Passage",
    "Retriever",
    "WholeKnowledge",
    "estimate_tokens",
    "fold",
    "is_about_organisation",
    "is_public_url",
    "load_markdown_knowledge",
    "parse_markdown_knowledge",
]

_WORD = re.compile(r"\w+", re.UNICODE)

_ENGLISH_STOPWORDS = (
    "a",
    "an",
    "the",
    "is",
    "are",
    "am",
    "was",
    "were",
    "be",
    "been",
    "do",
    "does",
    "did",
    "you",
    "your",
    "we",
    "our",
    "us",
    "i",
    "me",
    "my",
    "to",
    "of",
    "in",
    "on",
    "at",
    "for",
    "and",
    "or",
    "can",
    "could",
    "would",
    "what",
    "how",
    "it",
    "its",
    "this",
    "that",
    "there",
    "if",
    "any",
    "with",
    "by",
    "from",
    "as",
    "have",
    "has",
    "will",
)
_SPANISH_STOPWORDS = (
    "el",
    "la",
    "los",
    "las",
    "un",
    "una",
    "unos",
    "unas",
    "de",
    "del",
    "en",
    "y",
    "o",
    "que",
    "es",
    "son",
    "por",
    "para",
    "con",
    "se",
    "su",
    "sus",
    "mi",
    "mis",
    "me",
    "te",
    "lo",
    "al",
)
# Matched with accents folded, so "bạn" also stops "bàn" and "bán". The five most
# common words ("các", "bạn", "của", "cho", "mình") stay despite folding onto
# "cửa", "chợ" and the name "Minh", because they decide rankings more often than
# those words are searched for. Other words that fold into a common content word
# or a name ("tôi" and "tối", "đã" and "Đà Nẵng", "nhà") are left out.
_VIETNAMESE_STOPWORDS = (
    "các",
    "những",
    "của",
    "với",
    "cho",
    "được",
    "không",
    "đó",
    "để",
    "một",
    "bạn",
    "mình",
    "ạ",
    "nhé",
    "cũng",
    "sẽ",
    "nên",
    "hay",
    "hoặc",
    "rất",
)
DEFAULT_STOPWORDS = frozenset((*_ENGLISH_STOPWORDS, *_SPANISH_STOPWORDS, *_VIETNAMESE_STOPWORDS))
"""A small English, Spanish and Vietnamese stop list. Pass your own for other languages.

"when" and "where" are deliberately kept as search terms: in an inbox they carry
the intent of the question (opening hours, location).
"""


MAX_REPLIES = 8
"""The most ``Reply:`` lines one entry may carry: one per language."""

WHOLE_LIMIT = 100_000
"""The most entries a whole-knowledge answer asks for: more than any knowledge base has."""

MAX_URL_LENGTH = 2048
"""The longest public URL an entry may carry."""

_URL_UNSAFE = re.compile(r"[\s\x00-\x1f\x7f<>\"`]")


def is_public_url(value: object) -> bool:
    """Whether ``value`` is an absolute https URL fit to show the public.

    It needs the ``https`` scheme and a host, and may not carry a user name or
    password, white space, control characters, or more than
    :data:`MAX_URL_LENGTH` characters.
    """
    if not isinstance(value, str) or not value or len(value) > MAX_URL_LENGTH:
        return False
    if _URL_UNSAFE.search(value):
        return False
    try:
        parts = urlsplit(value)
        port_ok = parts.port is None or parts.port > 0
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and bool(parts.hostname)
        and parts.username is None
        and parts.password is None
        and port_ok
    )


@dataclass(frozen=True)
class KnowledgeEntry:
    """One entry in a client's knowledge base.

    ``keywords`` are extra search terms, such as the same idea in another
    language, indexed but never shown to the sender. ``url`` is the optional
    public page the entry is about (an absolute https URL, see
    :func:`is_public_url`). It is the only part of an entry a reply may show
    the public, and only when the client sets ``delivery.show_sources``; the
    id and title are for staff.

    ``expires`` is the optional last day the entry is true, such as the day
    of an upcoming event, in the organisation's timezone. From the next day
    on, an answer never uses it (see :meth:`is_current`), whether or not the
    knowledge file has been synced again since.
    """

    id: str
    title: str
    text: str = field(repr=False)
    keywords: tuple[str, ...] = ()
    url: str | None = None
    expires: date | None = None
    replies: tuple[tuple[str, str], ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        if self.url is not None and not is_public_url(self.url):
            raise ValueError(
                f"knowledge entry {self.id!r}: url must be an absolute https URL "
                "with a host and no user name or password"
            )
        expires: object = self.expires
        if expires is not None and (not isinstance(expires, date) or isinstance(expires, datetime)):
            raise ValueError(f"knowledge entry {self.id!r}: expires must be a date")

    def is_current(self, today: date) -> bool:
        """Whether the entry may be used on ``today``: it has no expiry, or not yet past it."""
        return self.expires is None or today <= self.expires

    def reply(self, language: str) -> str | None:
        """The short reply a quick reply tap sends in ``language``, or None when there is none.

        Written inside the entry (``Reply:`` for English, ``Reply (vi):`` for another language),
        it is sent as it is on a tap and never shown to the model as knowledge. Whether its
        times, amounts, links and emails come from the entry's own text is checked by
        :func:`inbox_core.knowledge.replies.reply_problems`.
        """
        return dict(self.replies).get(language)


@dataclass(frozen=True)
class Passage:
    """An entry a retriever found, with its score.

    ``phrase_match`` is True when the query, once stop words and greetings
    (:data:`FILLER_WORDS`) are left out, has exactly the words of the entry's
    title or of one of its keywords, in any order. The entry's author said
    that is what it answers, so it is relevant however low its score: a
    short question made of words most entries share scores low in BM25
    however well it names the entry. A retriever that cannot tell leaves it
    False.

    ``floored`` is True when the retriever already judged the passage relevant enough to use
    (hybrid search, whose score is a fused rank, not BM25 units), so an answer does not hold
    it to ``min_score`` again. ``keyword`` is then True when the keyword list voted for it
    (it cleared ``min_score`` or was a phrase match), which is what a follow-up's second
    search looks for.
    """

    entry: KnowledgeEntry
    score: float
    phrase_match: bool = False
    floored: bool = False
    keyword: bool = False


@runtime_checkable
class Retriever(Protocol):
    """Finds the knowledge entries most relevant to a query."""

    def search(self, query: str, *, limit: int) -> Sequence[Passage]:
        """Up to ``limit`` passages, best first, each with a positive score."""
        ...


_UNDECOMPOSED = str.maketrans({"đ": "d", "Đ": "D"})
"""Letters Unicode does not decompose into a base letter and a mark."""


def fold(text: str) -> str:
    """``text`` in lower case with its accents removed: "Đà Nẵng" becomes "da nang"."""
    decomposed = unicodedata.normalize("NFKD", text.translate(_UNDECOMPOSED).lower())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _tokens(text: str, stopwords: frozenset[str]) -> list[str]:
    words = (word for word in _WORD.findall(fold(text)) if word not in stopwords)
    return [word[:-1] if len(word) > 3 and word.endswith("s") else word for word in words]


ABOUT_WORDS = frozenset(
    (
        # English
        "who",
        "about",
        "tell",
        "more",
        "know",
        "explain",
        "describe",
        "info",
        "information",
        "organisation",
        "organization",
        # Spanish
        "quien",
        "quienes",
        "sobre",
        "acerca",
        "hace",
        "hacen",
        # Vietnamese, without accents
        "la",
        "gi",
        "ai",
        "ve",
        "lam",
        "gioi",
        "thieu",
        "cho",
        "toi",
        "biet",
        "ban",
        "minh",
        "to",
        "chuc",
    )
)
"""Words that, beside the organisation's name, still only ask what the organisation is.

"What is <name>?", "Tell me about <name>", "Who are you?", "¿Quién es <name>?"
and "<name> là gì?" are all made of these, stop words and the name.
"""

FILLER_WORDS = frozenset(
    (
        # English
        "hi",
        "hello",
        "hey",
        "please",
        "thanks",
        "thank",
        "exactly",
        "actually",
        "just",
        "really",
        # Spanish
        "hola",
        "buenas",
        "buenos",
        "dias",
        "gracias",
        "exactamente",
        # Vietnamese, without accents
        "xin",
        "chao",
        "oi",
        "vay",
        "nhe",
        "nha",
        "cam",
        "on",
    )
)
"""Greetings and politeness, which may surround such a question but are not one alone."""


def is_about_organisation(
    query: str, name: str, *, stopwords: frozenset[str] = DEFAULT_STOPWORDS
) -> bool:
    """Whether ``query`` only asks what the organisation called ``name`` is.

    True when every word of ``query``, once stop words are left out, is a
    word of ``name``, one of :data:`ABOUT_WORDS` or one of
    :data:`FILLER_WORDS`, and at least one is of the first two kinds. A
    question with a subject of its own ("Where is <name>?", "Does <name> fix
    tyres?") is False, and so is a greeting alone ("Hello?").

    A knowledge base names its organisation in nearly every entry, so the
    name's words carry almost no weight in a word-matching search, and a
    question made of nothing else matches every entry weakly and none well.
    """
    folded_stopwords = frozenset(fold(word) for word in stopwords)
    words = set(_tokens(query, folded_stopwords))
    asking = set(_tokens(name, folded_stopwords)) | _ABOUT
    return bool(words & asking) and words <= asking | _FILLER


_ABOUT = frozenset(_tokens(" ".join(ABOUT_WORDS), frozenset()))
_FILLER = frozenset(_tokens(" ".join(FILLER_WORDS), frozenset()))


class InMemoryRetriever:
    """BM25 over a fixed set of entries. Deterministic: ties keep corpus order.

    Phrase matches (:attr:`Passage.phrase_match`) come first, then the rest,
    each by score. A phrase match never changes a score.
    """

    def __init__(
        self,
        entries: Iterable[KnowledgeEntry],
        *,
        k1: float = 1.5,
        b: float = 0.75,
        stopwords: frozenset[str] = DEFAULT_STOPWORDS,
    ) -> None:
        self.entries = tuple(entries)
        ids = [entry.id for entry in self.entries]
        duplicates = sorted({entry_id for entry_id in ids if ids.count(entry_id) > 1})
        if duplicates:
            raise ValueError(f"duplicate knowledge entry id(s): {', '.join(duplicates)}")
        self._stopwords = frozenset(fold(word) for word in stopwords)
        self._k1 = k1
        self._b = b
        self._docs = [
            Counter(
                _tokens(
                    " ".join((entry.title, entry.title, *entry.keywords, entry.text)),
                    self._stopwords,
                )
            )
            for entry in self.entries
        ]
        lengths = [sum(doc.values()) for doc in self._docs]
        self._lengths = lengths
        self._average = (sum(lengths) / len(lengths)) if lengths else 0.0
        frequency = Counter(term for doc in self._docs for term in doc)
        count = len(self._docs)
        self._idf = {
            term: math.log(1 + (count - df + 0.5) / (df + 0.5)) for term, df in frequency.items()
        }
        self._phrases = [
            frozenset(
                phrase for text in (entry.title, *entry.keywords) if (phrase := self._phrase(text))
            )
            for entry in self.entries
        ]

    def _phrase(self, text: str) -> frozenset[str]:
        """The words of ``text`` a phrase match compares: no stop words or greetings."""
        return frozenset(_tokens(text, self._stopwords)) - _FILLER

    def search(self, query: str, *, limit: int) -> list[Passage]:
        """The best ``limit`` entries with a positive score."""
        terms = _tokens(query, self._stopwords)
        phrase = self._phrase(query)
        scored: list[Passage] = []
        for entry, doc, length, phrases in zip(
            self.entries, self._docs, self._lengths, self._phrases, strict=True
        ):
            score = 0.0
            for term in terms:
                tf = doc.get(term, 0)
                if not tf:
                    continue
                norm = self._k1 * (1 - self._b + self._b * length / (self._average or 1.0))
                score += self._idf[term] * tf * (self._k1 + 1) / (tf + norm)
            if score > 0:
                scored.append(Passage(entry, round(score, 6), bool(phrase) and phrase in phrases))
        scored.sort(key=lambda passage: (passage.phrase_match, passage.score), reverse=True)
        return scored[:limit]


def estimate_tokens(text: str) -> int:
    """About how many model tokens ``text`` is: one per four bytes of UTF-8, rounded up.

    No tokenizer is needed. Measured on Gemini Flash-Lite, a 33,694-byte
    knowledge base in English and Vietnamese was about 8,230 tokens, which this
    puts at 8,424: a little over, the safe side for a size limit. Scripts with
    three-byte characters (Chinese, Japanese) can run to more tokens than this.
    """
    return math.ceil(len(text.encode("utf-8")) / 4)


class WholeKnowledge:
    """Every entry, in corpus order, whatever the query: whole-knowledge answering.

    A :class:`Retriever` that does not rank. Each passage has score 1.0 and is
    never a phrase match, because nothing was matched; the reply's sources are
    the entries the generator says it used, not these.
    ``tokens`` is the estimated size of the knowledge as a generator is given
    it, which ``knowledge.whole_max_tokens`` limits.
    """

    def __init__(self, entries: Iterable[KnowledgeEntry]) -> None:
        self.entries = tuple(entries)
        ids = [entry.id for entry in self.entries]
        duplicates = sorted({entry_id for entry_id in ids if ids.count(entry_id) > 1})
        if duplicates:
            raise ValueError(f"duplicate knowledge entry id(s): {', '.join(duplicates)}")
        self.tokens = estimate_tokens(
            "\n\n".join(f"[{entry.id}] {entry.title}\n{entry.text}" for entry in self.entries)
        )

    def search(self, query: str, *, limit: int) -> list[Passage]:
        """The first ``limit`` entries, each with score 1.0."""
        return [Passage(entry, 1.0) for entry in self.entries[:limit]]


_KEYWORDS = re.compile(r"^keywords:\s*(.*)$", re.IGNORECASE)
_URL = re.compile(r"^url:\s*(.*)$", re.IGNORECASE)
_EXPIRES = re.compile(r"^expires:\s*(.*)$", re.IGNORECASE)
_REPLY = re.compile(r"^reply(?:\s*\(\s*([a-z]{2,8})\s*\))?:\s*(.*)$", re.IGNORECASE)
REPLY_LANGUAGE = "en"
"""The language of a plain ``Reply:`` line."""
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def load_markdown_knowledge(path: str | Path) -> tuple[KnowledgeEntry, ...]:
    """Entries from a Markdown file of ``## <id> <title>`` sections.

    Text before the first ``##`` heading is ignored. A section may start with a
    ``Keywords: a, b`` line, a ``URL: https://...`` line and an
    ``Expires: YYYY-MM-DD`` line, in any order: the URL is the entry's public
    page, and the date the last day it is true (:attr:`KnowledgeEntry.expires`).
    Raises ValueError for a missing title, an empty section, a duplicate id, a
    URL that is not an absolute https URL, an expiry that is not a date, or a
    file with no entries.

    A reader older than the ``Expires`` line reads it as the first line of the
    entry's text, which is why :func:`inbox_core.knowledge.sync.render` writes
    it after the other two.
    """
    source = Path(path)
    return parse_markdown_knowledge(source.read_text(encoding="utf-8"), source.name)


def parse_markdown_knowledge(text: str, name: str = "knowledge") -> tuple[KnowledgeEntry, ...]:
    """Entries from Markdown text, read as :func:`load_markdown_knowledge` reads a file.

    ``name`` labels the text in error messages.
    """
    entries: list[KnowledgeEntry] = []
    blocks = re.split(r"^## ", text, flags=re.MULTILINE)[1:]
    for block in blocks:
        head, _, body = block.partition("\n")
        entry_id, _, title = head.strip().partition(" ")
        if not title.strip():
            raise ValueError(f"{name}: entry {entry_id!r} has no title")
        lines = body.strip().splitlines()
        keywords: tuple[str, ...] = ()
        url: str | None = None
        expires: date | None = None
        replies: dict[str, str] = {}
        for _ in range(3 + MAX_REPLIES):
            head_line = lines[0].strip() if lines else ""
            if (match := _REPLY.match(head_line)) and match.group(2).strip():
                code = (match.group(1) or REPLY_LANGUAGE).lower()
                if code in replies:
                    raise ValueError(f"{name}: entry {entry_id!r} has two replies in {code!r}")
                replies[code] = " ".join(match.group(2).split())
            elif not keywords and (match := _KEYWORDS.match(head_line)):
                keywords = tuple(word.strip() for word in match.group(1).split(",") if word.strip())
            elif url is None and (match := _URL.match(head_line)):
                url = match.group(1).strip()
            elif expires is None and (match := _EXPIRES.match(head_line)):
                expires = _expiry(match.group(1).strip(), name, entry_id)
            else:
                break
            lines = lines[1:]
        body_text = "\n".join(lines).strip()
        if not body_text:
            raise ValueError(f"{name}: entry {entry_id!r} is empty")
        if any(entry.id == entry_id for entry in entries):
            raise ValueError(f"{name}: duplicate entry id {entry_id!r}")
        try:
            entries.append(
                KnowledgeEntry(
                    entry_id,
                    title.strip(),
                    body_text,
                    keywords,
                    url,
                    expires,
                    tuple(sorted(replies.items())),
                )
            )
        except ValueError as exc:
            raise ValueError(f"{name}: {exc}") from None
    if not entries:
        raise ValueError(f"{name}: no entries (expected '## <id> <title>' sections)")
    return tuple(entries)


def _expiry(value: str, name: str, entry_id: str) -> date:
    if _ISO_DATE.match(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise ValueError(f"{name}: entry {entry_id!r} has an expiry that is not a YYYY-MM-DD date")
