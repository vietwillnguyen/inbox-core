"""The assistant's own fixed replies: who it is, and that a visitor is not forgotten.

Two short replies are built in, in English and Vietnamese, because a client
would otherwise have to remember to write them, and a missing one leaves a
visitor without an answer:

- **The identity answer.** "Are you a bot?", "is this an AI?", "am I talking
  to a real person?", "bạn là AI à?" and their usual variants get an honest,
  fixed answer: this is an automated assistant for the organisation, and a
  person can take over. :func:`identity_question` recognises the question in
  code, with no model call, so it never reaches the classifier or a generator,
  which could only hand it off ("nothing in the knowledge answers this") or
  answer it badly. It matches only a message that is the question and nothing
  more (with a greeting or a filler word or two around it), so "are you a bot?
  I need to cancel my booking" is triaged like any other message.
- **The still-waiting note.** When a visitor writes again after a hand-off that
  nobody has answered for ``delivery.reengage_after_hours``, and the
  assistant's normal rules cannot answer either, the visitor is told they have
  not been forgotten (see :mod:`inbox_core.pipeline`, "Stepping back in").

A client may replace either text, by language, in its configuration
(``delivery.identity``, ``delivery.still_waiting``); see
:meth:`inbox_core.config.ClientConfig.identity_text` and
:meth:`inbox_core.config.ClientConfig.still_waiting_text`. The built-in texts
name the organisation (``{organisation}``) and nothing else, and are sent as
fixed text: in ``draft`` mode too, within the caps, and nothing in ``off``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType

from inbox_core.knowledge import fold

__all__ = [
    "IDENTITY_LANGUAGES",
    "IDENTITY_TEXTS",
    "STILL_WAITING_TEXTS",
    "identity_question",
]

IDENTITY_TEXTS: Mapping[str, str] = MappingProxyType(
    {
        "en": (
            "I'm an automated assistant for {organisation}. I can answer common questions, "
            "and a person from the team can take over whenever you like - just ask."
        ),
        "vi": (
            "Mình là trợ lý tự động của {organisation}. Mình có thể trả lời các câu hỏi "
            "thường gặp, và một người trong đội ngũ có thể tiếp nhận bất cứ lúc nào bạn "
            "muốn - bạn chỉ cần nhắn nhé."
        ),
    }
)
"""The built-in identity answer, by language."""

STILL_WAITING_TEXTS: Mapping[str, str] = MappingProxyType(
    {
        "en": (
            "We have not forgotten you. A person from {organisation} will reply here "
            "as soon as they can."
        ),
        "vi": (
            "Chúng tôi chưa quên bạn đâu. Một người của {organisation} sẽ trả lời bạn "
            "tại đây sớm nhất có thể."
        ),
    }
)
"""The built-in still-waiting note, by language."""

IDENTITY_LANGUAGES: frozenset[str] = frozenset(IDENTITY_TEXTS)
"""The languages :func:`identity_question` recognises the question in."""

MAX_QUESTION = 120
"""The longest message, once folded, that is read as only an identity question."""


def _any(*words: str) -> str:
    return "(?:" + "|".join(words) + ")"


# English, folded: lower case, no accents, punctuation and emoji gone.
_EN_OPEN = _any(
    "hi", "hello", "hey", "hiya", "yo", "alo", "ok", "okay", "so", "um", "sorry", "excuse me",
    "hi there", "hello there", "hey there", "quick question", "just wondering", "just curious",
    "wait", "honestly", "seriously", "btw", "lol", "haha",
)  # fmt: skip
_EN_SURE = _any(
    "bot", "robot", "ai", "a i", "chatbot", "chat bot", "ai bot", "ai chatbot",
    "human", "human being", "person", "real person", "real human", "live person",
    "ai generated", "virtual assistant", "ai assistant",
    "automated assistant", "automated system", "automated account", "automated reply",
    "automated message", "automated response",
)  # fmt: skip
"""What "it" or "that" may be asked to be. Not "automated" or "a machine": a product can be."""
_EN_WHAT = _any(_EN_SURE, "automated", "auto reply", "autoreply")
"""What "this", this chat, its replies or "you" may be asked to be."""
_EN_YOU = _any(_EN_WHAT, "real", "machine", "computer", "program", "assistant")
"""What "you" may be asked to be."""
_EN_A = r"(?:(?:a|an|the|some|some kind of|a real|an actual|actually|really|real|just)\s+)*"
_EN_THING = rf"{_EN_A}{_EN_WHAT}"
_EN_YOU_THING = rf"{_EN_A}{_EN_YOU}"
_EN_OR = rf"(?:\s+or\s+{_EN_YOU_THING}|\s+or\s+not|\s+or\s+what)?"
_EN_CLOSE = _any(
    "right", "really", "then", "lol", "haha", "though", "too", "by any chance", "just curious",
    "just wondering", "i wonder", "or not", "be honest", "honestly", "please", "pls", "thanks",
    "here", "there",
)  # fmt: skip
_EN_CORE = _any(
    rf"(?:are|r)\s+(?:you|u|ya)\s+{_EN_YOU_THING}{_EN_OR}",
    rf"(?:is|are)\s+(?:that|it)\s+{_EN_A}{_EN_SURE}{_EN_OR}",
    rf"(?:is|are)\s+(?:this|these replies|this chat|this account)\s+{_EN_THING}{_EN_OR}",
    rf"(?:am\s+i|are\s+we)\s+(?:talking|speaking|chatting|writing|texting|messaging)\s+"
    rf"(?:to|with)\s+{_EN_YOU_THING}{_EN_OR}",
    rf"(?:you\s+are|youre|you re|ur|u r)\s+{_EN_YOU_THING}{_EN_OR}",
    r"(?:is|are)\s+(?:there\s+)?(?:a|any)?\s*(?:real\s+)?(?:human|person|people|one)\s+"
    r"(?:there|here|reading this|on the other side|behind this)",
    r"who\s+(?:are\s+you|is\s+this|am\s+i\s+(?:talking|speaking|chatting)\s+(?:to|with))",
    rf"(?:is|are)\s+(?:this|these|your)\s+(?:reply|replies|answer|answers|message|messages|"
    rf"response|responses)\s+{_EN_THING}",
)
_ENGLISH = re.compile(
    rf"(?:{_EN_OPEN}\s+)*{_EN_CORE}(?:\s+{_EN_CLOSE})*",
)

# Vietnamese, folded the same way, so "bạn là AI à" reads "ban la ai a".
_VI_OPEN = _any(
    "alo", "a lo", "hi", "hello", "chao", "chao ban", "xin chao", "ban oi", "ad oi",
    "admin oi", "shop oi", "em oi", "anh oi", "chi oi", "page oi", "cho minh hoi",
    "cho em hoi", "cho hoi", "minh hoi", "em hoi", "hoi chut", "cho minh hoi chut",
    "cho hoi chut", "oi", "uh", "um", "ua",
)  # fmt: skip
_VI_YOU = _any(
    "ban", "b", "em", "anh", "chi", "ad", "admin", "shop", "page", "cau", "minh",
    "ben ban", "ben minh", "ben nay",
)  # fmt: skip
"""A subject that is the one answering, not "this" or "that"."""
_VI_WHO = _any(_VI_YOU, "day", "nay", "do")
_VI_SURE = _any(
    "bot", "robot", "ai", "a i", "chatbot", "chat bot", "tri tue nhan tao",
    "nguoi may", "nguoi", "nguoi that", "con nguoi",
)  # fmt: skip
"""What anything may be asked to be. Not "may" or "tu dong": a product can be."""
_VI_WHAT = _any(_VI_SURE, "may", "tu dong", "tin nhan tu dong", "tra loi tu dong")
"""What the one answering, or its messages, may be asked to be."""
_VI_A = r"(?:(?:mot|con|1)\s+)?"
_VI_THING = rf"{_VI_A}{_VI_WHAT}(?:\s+that)?(?:\s+hay\s+(?:la\s+)?{_VI_WHAT}(?:\s+that)?)?"
_VI_SURE_THING = _any(
    rf"{_VI_A}{_VI_SURE}(?:\s+that)?(?:\s+hay\s+(?:la\s+)?{_VI_WHAT}(?:\s+that)?)?",
    rf"{_VI_A}{_VI_WHAT}(?:\s+that)?\s+hay\s+(?:la\s+)?{_VI_SURE}(?:\s+that)?",
)
_VI_IS = _any("co phai la", "co phai", "phai la", "phai", "la", "co la")
_VI_CLOSE = _any(
    "a", "ah", "ha", "ak", "z", "v", "vay", "the", "chu", "khong", "ko", "k", "kh",
    "hong", "hok", "hem", "phai khong", "phai ko", "phai k", "dung khong", "dung ko", "dung k",
    "do", "day", "nhi", "nha", "sao", "hay sao", "luon", "ban", "b", "ad", "shop", "oi",
    "a ban", "ha ban", "vay ban", "the ban", "nhe", "ne",
)  # fmt: skip
_VI_CORE = _any(
    rf"(?:{_VI_YOU}\s+{_VI_IS}\s+{_VI_THING}|(?:{_VI_WHO}\s+)?{_VI_IS}\s+{_VI_SURE_THING})"
    rf"(?:\s+(?:dang\s+)?(?:tra loi|rep|nhan tin))?",
    rf"(?:(?:{_VI_WHO}|minh|toi|em)\s+)?(?:dang\s+)?(?:noi chuyen|chat|nhan tin|tro chuyen)\s+"
    rf"(?:voi|cung)\s+{_VI_THING}",
    rf"(?:tin nhan|cau tra loi|tra loi)(?:\s+nay)?\s+(?:la\s+|co phai\s+)?{_VI_THING}",
)
_VIETNAMESE = re.compile(
    rf"(?:{_VI_OPEN}\s+)*{_VI_CORE}(?:\s+{_VI_CLOSE})*",
)

_NOT_A_WORD = re.compile(r"[^a-z0-9]+")


def _folded(text: str) -> str:
    return _NOT_A_WORD.sub(" ", fold(text)).strip()


def identity_question(text: str) -> str | None:
    """``"en"`` or ``"vi"`` if ``text`` is only asking whether the assistant is a bot.

    Case, accents, punctuation and emoji do not matter. None for anything else,
    including a message that asks it alongside something more.
    """
    folded = _folded(text)
    if not folded or len(folded) > MAX_QUESTION:
        return None
    if _ENGLISH.fullmatch(folded):
        return "en"
    if _VIETNAMESE.fullmatch(folded):
        return "vi"
    return None
