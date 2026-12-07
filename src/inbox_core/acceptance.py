"""The acceptance check: a reply never tells someone they are accepted.

Whether a volunteer, an applicant or a student is taken on is a person's
decision. A knowledge base says how to apply, and a model given it can still
answer "Can I help with your social media?" as if the answer were already yes.
The answer rules forbid that (:func:`inbox_core.prompts.render_answer_instructions`);
:func:`states_acceptance` is the check in code, run on every grounded reply by
:class:`inbox_core.handlers.GroundedAnswer`, which hands such a reply to a
person.

It looks for a reply that says so outright, in English or Vietnamese (accents
optional), such as:

- "you are accepted", "you've been approved", "you're now signed up",
  "you are on the team";
- "your place is confirmed", "your application has been approved";
- "welcome to the team", "welcome aboard", "you got the role";
- "we accept you", "we'd be happy to hire you";
- "you can start right away";
- "bạn đã được chấp nhận", "chúc mừng bạn đã trúng tuyển",
  "chào mừng bạn gia nhập", "bạn đã có chỗ".

A condition is not a claim: "once you are signed up", "after you're accepted",
"nếu bạn được duyệt", "after you fill in the form, your place is confirmed" and
"your spot is confirmed when you get our email" pass. Nor is a welcome to a
place: "chào mừng bạn đến với ..." passes unless it is "... đến với đội".

What it cannot catch is an implication, such as a bare "Yes!" to "Can I
help?": the answer rules are what keep that out, and the groundedness eval's
``must_not_answer`` is what measures it.
"""

from __future__ import annotations

import re

from inbox_core.knowledge import fold

__all__ = ["states_acceptance"]

_ACCEPTED = (
    r"accepted|approved|selected|chosen|hired|admitted|enrolled|signed up|registered|"
    r"confirmed|on board|onboard|on the team|part of the team|in the team|"
    r"in the program|in the programme"
)

_CLAIMS = tuple(
    re.compile(pattern)
    for pattern in (
        # English
        rf"\byou(?:'re| are|'ve been| have been| were| got)\s+"
        rf"(?:(?:now|officially|already|all|definitely)\s+)?(?:been\s+)?(?:{_ACCEPTED})\b",
        r"\byour (?:place|spot|seat|position|role|application|registration|sign-?up)\b"
        r"(?:\s+[\w-]+){0,5}?\s+(?:is|has been|was)\s+(?:(?:now|already)\s+)?"
        r"(?:confirmed|secured|reserved|approved|accepted|guaranteed|successful)\b",
        r"\bwelcome (?:to the team|aboard|on board|to the family)\b",
        r"\byou(?:'ve| have)? got (?:the|a) (?:place|spot|seat|role|position|job)\b",
        r"\bwe(?:'d| would| will|'ll|'ve| have)?\s+(?:(?:be happy|be glad|love) to\s+|gladly\s+)?"
        r"(?:accept(?:ed)?|approve[d]?|hire[d]?|select(?:ed)?|enrol(?:led)?) you\b",
        r"\bwe(?:'d| would| will|'ll)? (?:be happy to |gladly )?take you on\b",
        r"\byou can start (?:right away|immediately|today|tomorrow|this week|next week)\b",
        # Vietnamese, without accents
        r"\bban (?:da |dang )?duoc (?:nhan vao|chap nhan|duyet|phe duyet|tuyen|tuyen chon|"
        r"chon vao|xac nhan tham gia)\b",
        r"\bban da (?:trung tuyen|dang ky thanh cong|tro thanh tinh nguyen vien)\b",
        r"\bchuc mung ban (?:da )?(?:duoc|trung tuyen|tro thanh|gia nhap)\b",
        r"\bchao mung ban (?:da )?(?:gia nhap|tham gia|den voi (?:doi|nhom|team|gia dinh))\b",
        r"\bban da co (?:cho|suat|vi tri)\b",
    )
)

_CONDITION_WORD = (
    r"(?:once|when|whenever|after|if|until|unless|before|whether|"
    r"khi|sau khi|neu|mot khi|truoc khi)"
)

_CONDITION = re.compile(rf"\b{_CONDITION_WORD}\b(?:\W+\w+){{0,6}}\W*$")
"""A condition ending just before a claim: "once you are signed up"."""

_TRAILING_CONDITION = re.compile(rf"(?:\s+[\w'-]+){{0,3}}?\s+{_CONDITION_WORD}\b")
"""A condition right after a claim: "is confirmed when you get our email"."""


def states_acceptance(text: str) -> bool:
    """Whether ``text`` tells someone they are accepted, approved or have a place.

    ``text`` is read without case or accents. A claim that follows a condition
    in its own sentence ("once you are registered") or is followed by one within
    three words ("is confirmed when you get our email") does not count.
    """
    folded = fold(text).replace("\N{RIGHT SINGLE QUOTATION MARK}", "'")
    for pattern in _CLAIMS:
        for match in pattern.finditer(folded):
            before = re.split(r"[.!?;\n]", folded[: match.start()])[-1]
            if _CONDITION.search(before) or _TRAILING_CONDITION.match(folded, match.end()):
                continue
            return True
    return False
