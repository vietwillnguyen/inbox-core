"""Social media captions as knowledge: de-identified, and read for the dates they give.

:func:`deidentify` removes what could identify a person from a caption before
it is stored or shown to a model: web links, email addresses, phone numbers,
``@handles``, ``#hashtags`` and personal names. Names cannot be recognised
for certain without a model, and a caption must lose them before any model
sees it, so the rule is deliberately blunt and errs towards removing too
much. A capitalised word survives only if it is

- a word of the organisation's name or of a phrase the client keeps
  (``keep``: place names, the names of its own programmes), matched ignoring
  case and accents;
- a calendar or common event word ("Saturday", "December", "Christmas",
  "Workshop"), a language or nationality, or a common acronym;
- at the start of a sentence, a common English or Vietnamese word ("Join",
  "Thanks", "Hôm"); a word in capitals throughout is read the same way,
  wherever it is.

Every other capitalised word is taken for a name and becomes ``[name]``, and
neighbouring names ("[name], [name] and [name]") become one. A capitalised
word after a title or kinship word ("Mr", "Teacher", "cô", "thầy", "anh") and
a run of capitalised words that starts with a common Vietnamese family name
("Nguyễn Văn ...") are names even when they are also common words.
Vietnamese words are compared with their accents, so the given name "Thu" is
not the weekday word "thứ".

A name written without a capital letter is not caught, and a common word used
as a name at the start of a sentence ("Hope ...") is kept. The secret gate
still checks the result for contact details, and the knowledge pull request is
the reviewer's check for the rest.

:func:`find_dates` lists the calendar days a caption names, read against the
day it was posted: written dates ("14 December", "Dec 14th", "14/12",
"14.12.2026", "ngày 14 tháng 12"), day ranges ("14-16 December"), and, when it
names no written date, "yesterday", "today", "tonight", "tomorrow" (the
same-day words only when asked: see :func:`find_dates`) and weekdays that
say which week they mean: "this Saturday", "next Saturday" and "thứ Bảy
này" are the coming one (never the post day for "next"), "thứ Bảy tuần sau"
and "thứ Bảy tuần tới" the one in the following week, and
"last Saturday" and "thứ Bảy tuần trước" the one before the post. "thứ Bảy
tới" is not read, since without accents it is "thứ Bảy tối" (Saturday
evening). A weekday on its own ("the trip on
Sunday") may look back or ahead, so it is not a date. A date without a year
is put in the year that brings it nearest the post. A weekday written beside
a date must agree with it, or the date is dropped. Recurring days ("every
Saturday", "mỗi thứ Bảy") are not dates, and neither are ordinals that read
like weekdays ("lần thứ hai", the second time).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

import phonenumbers

from inbox_core.knowledge import fold

__all__ = [
    "NAME",
    "DateOrder",
    "FoundDates",
    "deidentify",
    "describe_days",
    "find_dates",
]

NAME = "[name]"
"""What a removed personal name becomes."""

DateOrder = Literal["dmy", "mdy"]
"""How a numeric date such as 3/4 is read: day first, or month first."""

# ---------------------------------------------------------------------------
# De-identification
# ---------------------------------------------------------------------------

_URL = re.compile(
    r"(?i)\b(?:https?://|www\.)\S+"
    r"|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|org|net|vn|io|co|edu|gov|info|ly|gl|gle)"
    r"(?:/\S*)?(?![\w.])"
)
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_HANDLE = re.compile(r"(?<![\w@])@[\w.]{1,30}\w")
_HASHTAG = re.compile(r"(?<![\w#])#\w+")
_LONG_NUMBER = re.compile(r"(?<![\w/.:])\+?\(?\d(?:[\s\-()]?\d){8,14}(?![\w/.:])")
_WORD = re.compile(r"[^\W\d_]+(?:['\u2019][^\W\d_]+)*")
_SENTENCE_END = re.compile(r"[.!?\u2026\n]")


def _words(text: str) -> list[str]:
    return text.split()


_SAFE_ANYWHERE = frozenset(
    _words(
        """
        i january february march april may june july august september october november december
        jan feb mar apr jun jul aug sep sept oct nov dec monday tuesday wednesday thursday
        friday saturday sunday mon tue tues wed thur thurs fri sat am pm ok faq dm rsvp asap tba
        tbc tbd covid ngo esl ielts toefl stem diy usa uk eu un vs christmas xmas noel easter
        halloween thanksgiving valentine valentines new year years lunar eve mid autumn summer
        winter spring fall season holiday holidays day days week weeks weekend weekends morning
        afternoon evening night today tonight tomorrow party camp club class classes lesson
        lessons course workshop workshops fair fest festival fundraiser fundraising market open
        house school schools kindergarten centre center library volunteer volunteers
        volunteering student students kids children family families community charity donation
        donations drive program programs programme programmes project projects team birthday
        celebration graduation ceremony awards award gift gifts food meal lunch breakfast dinner
        trip tour visit field beach park cleanup clean sports sport football soccer art arts
        music dance games game movie film reading english vietnamese french spanish chinese
        korean japanese american australian british german canadian international vietnam asia
        giving black friday earth hour world environment health medical dental eye camp tết thứ
        """
    )
)
"""Capitalised words that are kept wherever they appear."""

_STARTERS = frozenset(
    _words(
        """
        a an the this that these those it its we our us you your they their he she his her him
        them there here what when where why how who which whose if so and but or also as at by
        for from in into on onto of off to with without after before during since until till
        about over under up down out all every each some many more most much few no not only
        just even still please thank thanks thankyou huge big special happy merry welcome join
        come don do did does doing done let check sign register save mark see meet look looking
        learn read find follow share help support donate give get got make made take took have
        has had be been being is are was were will would can could should might must shall one
        two three four five six seven eight nine ten first second third last next another other
        others great amazing wonderful beautiful fun good best love loved lovely such today
        tonight tomorrow yesterday now then again already soon finally once yes oh wow hi hello
        hey dear cheers congrats congratulations reminder update news announcement introducing
        celebrating spots limited free ready excited proud grateful missed missing hope wishing
        wish sending bring bringing dress wear remember note important attention calling stay
        tuned coming starting starts registration applications apply deadline location venue
        date time cost price fee fees tickets ticket details info information link bio tag
        comment like swipe click tap watch listen enjoy behind inside throwback flashback recap
        highlights photos pictures moments memories teachers parents everyone everybody someone
        anyone nothing something little lots plenty because while though although however
        meanwhile together back again our yours ours why who's what's here's there's it's that's
        let's we're we've we'll you're you'll they're i'm i've i'll don't can't won't didn't
        isn't aren't wasn't hiring needed wanted now open closed seeking urgent office
        cảm chúc hôm các những chúng mời tham đăng vào sáng chiều tối cùng
        một lớp buổi ngày tháng tuần cuối rất xin hãy hẹn gặp đội nhóm sự vui liên hè trẻ mùa
        năm tại địa thời giờ lịch chương dự quỹ quyên tình học giáo mỗi hằng hàng từ đến và với
        cho của để khi nếu là có không đã đang sẽ được bạn em anh chị chương trình hoạt động
        thông báo cập nhật nhắc lời đây đó này kính thân yêu mến nhớ hôm qua ai gì sao bao nhiêu
        thật cực siêu
        """
    )
)
"""Words kept when capitalised only at the start of a sentence, or in a line of capitals."""

_TITLES_FOLDED = frozenset(
    _words(
        """
        mr mrs ms miss mx dr prof teacher coach sister brother uncle aunt auntie aunty grandma
        grandpa granny father mother fr pastor rev sr madam mom mum dad
        """
    )
)
"""English titles and kinship words: the capitalised words after one are a name."""

_TITLES_VI = frozenset(
    _words(
        """
        anh chị em cô thầy bạn bé ông bà chú bác dì cậu mợ cháu con
        """
    )
)
"""Vietnamese titles and kinship words, with accents: "cô" is a title, "co" is not."""

_FAMILY_NAMES = frozenset(
    _words(
        """
        nguyen tran le pham hoang huynh phan vu vo dang bui do ho ngo duong ly dinh truong dao
        doan lam luong trinh cao ha ta chau quach thai tang tong kieu lieu khuc mac la
        """
    )
)
"""Common Vietnamese family names, without accents: a run of capitals they start is a name."""

_KEPT_PHRASES = (
    "việt nam",
    "chủ nhật",
    "trung thu",
    "giáng sinh",
    "tết nguyên đán",
    "hà nội",
    "hồ chí minh",
    "sài gòn",
    "đà nẵng",
    "hội an",
    "huế",
)
"""Phrases kept whole although their words alone would not be: Vietnam, its holidays and cities."""

_WEEKDAY_AFTER_THU = frozenset(
    _words(
        """
        hai ba tư năm sáu bảy
        """
    )
)
"""The weekday words after "thứ": thứ Hai is Monday, thứ Bảy Saturday."""


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _lower(word: str) -> str:
    return _nfc(word).lower().replace("\u2019", "'")


def _base(word: str) -> str:
    return _lower(word).split("'", 1)[0]


def _capitalised(word: str) -> bool:
    return word[:1].isupper()


def _all_caps(word: str) -> bool:
    letters = [c for c in word if c.isalpha()]
    return len(letters) > 1 and all(c.isupper() for c in letters)


@dataclass
class _Token:
    start: int
    end: int
    text: str
    initial: bool
    protected: bool = False
    name: bool = False


def _tokens(text: str) -> list[_Token]:
    tokens: list[_Token] = []
    position = 0
    initial = True
    for match in _WORD.finditer(text):
        if _SENTENCE_END.search(text, position, match.start()):
            initial = True
        tokens.append(_Token(match.start(), match.end(), match.group(0), initial))
        initial = False
        position = match.end()
    return tokens


def _phrases(keep: Iterable[str]) -> list[tuple[str, ...]]:
    found = []
    for phrase in (*keep, *_KEPT_PHRASES):
        words = tuple(fold(word) for word in _WORD.findall(phrase))
        if words:
            found.append(words)
    return sorted(set(found), key=len, reverse=True)


def _gap(text: str, left: _Token, right: _Token, allowed: str) -> bool:
    return re.fullmatch(allowed, text[left.end : right.start]) is not None


def _protect(text: str, tokens: Sequence[_Token], keep: Iterable[str]) -> None:
    folded = [fold(token.text) for token in tokens]
    for phrase in _phrases(keep):
        size = len(phrase)
        for i in range(len(tokens) - size + 1):
            if tuple(folded[i : i + size]) != phrase:
                continue
            if all(
                _gap(text, tokens[j], tokens[j + 1], r"[\s\-]+") for j in range(i, i + size - 1)
            ):
                for token in tokens[i : i + size]:
                    token.protected = True


def _mark_run(text: str, tokens: Sequence[_Token], start: int, gap: str) -> None:
    """Mark up to three capitalised words from ``start`` on, joined by ``gap``, as a name."""
    for j in range(start, min(start + 3, len(tokens))):
        token = tokens[j]
        if token.protected or not _capitalised(token.text):
            return
        if j > start and not _gap(text, tokens[j - 1], token, gap):
            return
        token.name = True


def _common(token: _Token) -> bool:
    word, base = _lower(token.text), _base(token.text)
    if word in _SAFE_ANYWHERE or base in _SAFE_ANYWHERE or fold(base) in _TITLES_FOLDED:
        return True
    starter = word in _STARTERS or base in _STARTERS
    return starter and (token.initial or _all_caps(token.text))


def _mark_names(text: str, tokens: Sequence[_Token]) -> None:
    for i, token in enumerate(tokens):
        word = _lower(token.text)
        following = i + 1 < len(tokens)
        titled = "'" not in word and (fold(word) in _TITLES_FOLDED or word in _TITLES_VI)
        if following and titled and _gap(text, token, tokens[i + 1], r"\.?\s+"):
            # "Mr. Smith", "cô Lan", "Teacher Anna".
            _mark_run(text, tokens, i + 1, r"\s+")
        if (
            following
            and not token.protected
            and _capitalised(token.text)
            and fold(word) in _FAMILY_NAMES
            and _capitalised(tokens[i + 1].text)
            and not tokens[i + 1].protected
            and _gap(text, token, tokens[i + 1], r"\s+")
        ):
            token.name = True
            _mark_run(text, tokens, i + 1, r"\s+")
    for i, token in enumerate(tokens):
        if token.name or token.protected or not _capitalised(token.text):
            continue
        previous = _lower(tokens[i - 1].text) if i > 0 else ""
        if previous == "thứ" and _lower(token.text) in _WEEKDAY_AFTER_THU:
            continue
        if previous == "tiếng":
            continue  # a language: "tiếng Anh" is English
        if not _common(token):
            token.name = True


_NAME_LIST = re.compile(
    r"\[name\](?:(?:\s*[,&+/]\s*|\s+(?:and|và|va|or|hoặc)\s+|\s+)\[name\])+", re.IGNORECASE
)


def _tidy(text: str) -> str:
    text = _NAME_LIST.sub(NAME, text)
    lines = []
    for line in text.splitlines():
        line = re.sub(r"[ \t]+", " ", line).strip()
        line = re.sub(r" +([,.!?;:)])", r"\1", line)
        line = re.sub(r"\(\s*\)", "", line)
        # A line that starts like a Markdown heading would end its entry early.
        line = line.lstrip("#").strip()
        lines.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def deidentify(text: str, *, keep: Iterable[str] = (), phone_regions: Sequence[str] = ()) -> str:
    """``text`` without links, contact details, handles, hashtags or personal names.

    ``keep`` lists words and phrases that are never names here: the
    organisation's name, place names, the names of its own programmes.
    Phone numbers are found in the formats of ``phone_regions`` and in
    international format. See the module docstring for what counts as a name.
    """
    text = _nfc(text)
    text = _EMAIL.sub(" ", text)
    text = _URL.sub(" ", text)
    for region in (*phone_regions, None):
        spans = [
            (m.start, m.end)
            for m in phonenumbers.PhoneNumberMatcher(text, region, phonenumbers.Leniency.VALID)
        ]
        for start, end in reversed(spans):
            text = text[:start] + " " + text[end:]
    text = _LONG_NUMBER.sub(" ", text)
    text = _HANDLE.sub(NAME, text)
    text = _HASHTAG.sub(" ", text)
    tokens = _tokens(text)
    _protect(text, tokens, keep)
    _mark_names(text, tokens)
    pieces: list[str] = []
    position = 0
    for token in tokens:
        if token.name:
            pieces.append(text[position : token.start])
            pieces.append(NAME)
            position = token.end
    pieces.append(text[position:])
    return _tidy("".join(pieces))


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------

# English names, never the locale's: a caption's words do not change with the machine.
_MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

_MONTHS = {name.lower(): number for number, name in enumerate(_MONTH_NAMES, start=1)}
_MONTHS.update({name[:3].lower(): number for number, name in enumerate(_MONTH_NAMES, start=1)})
_MONTHS["sept"] = 9
_MONTH = "|".join(sorted(_MONTHS, key=len, reverse=True))

_FULL_WEEKDAYS = {name.lower(): number for number, name in enumerate(_DAY_NAMES)}
_FULL_WEEKDAYS.update(
    {
        "thu hai": 0,
        "thu 2": 0,
        "thu ba": 1,
        "thu 3": 1,
        "thu tu": 2,
        "thu 4": 2,
        "thu nam": 3,
        "thu 5": 3,
        "thu sau": 4,
        "thu 6": 4,
        "thu bay": 5,
        "thu 7": 5,
        "chu nhat": 6,
    }
)
"""Weekdays named in full, in English and Vietnamese (without accents)."""

_WEEKDAYS = dict(_FULL_WEEKDAYS)
_WEEKDAYS.update({name[:3].lower(): number for number, name in enumerate(_DAY_NAMES)})
_WEEKDAYS.update({"tues": 1, "thur": 3, "thurs": 3, "cn": 6})
_WEEKDAYS.update({f"t{number + 2}": number for number in range(6)})
"""Weekdays as they may be written right beside a date: "Sat 14/12", "T7, 14/12"."""


def _alternation(words: Iterable[str]) -> str:
    return "|".join(re.escape(word) for word in sorted(words, key=len, reverse=True))


_WEEKDAY = _alternation(_WEEKDAYS)

_ORD = r"(?:st|nd|rd|th)?"
_TO = r"\s*(?:-|\u2013|\u2014|to|until|till|and|&|den|toi)\s*"
_YEAR = r"(?:,?\s+(?:nam\s+)?(?P<year>\d{4}))?"

_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "iso",
        re.compile(
            r"(?<![\d/.-])(?P<year>\d{4})-(?P<month>\d{1,2})-(?P<day>\d{1,2})(?![\d/-]|\.\d)"
        ),
    ),
    (
        "numeric-year",
        re.compile(
            r"(?<![\d/.-])(?P<a>\d{1,2})(?P<sep>[/.-])(?P<b>\d{1,2})(?P=sep)"
            r"(?P<year>\d{4}|\d{2})(?![\d/-]|\.\d)"
        ),
    ),
    (
        "numeric-range",
        re.compile(
            r"(?<![\d/.-])(?P<a1>\d{1,2})/(?P<b1>\d{1,2})"
            r"\s*(?:-|\u2013|\u2014|to|den|toi)\s*"
            r"(?P<a>\d{1,2})/(?P<b>\d{1,2})(?:/(?P<year>\d{4}))?(?![\d/%-]|\.\d)"
        ),
    ),
    (
        "numeric",
        re.compile(r"(?<![\d/.-])(?P<a>\d{1,2})/(?P<b>\d{1,2})(?![\d/%-]|\.\d)"),
    ),
    (
        "day-month",
        re.compile(
            rf"(?<![\d/.-])(?P<day>\d{{1,2}}){_ORD}(?:{_TO}(?P<day2>\d{{1,2}}){_ORD})?"
            rf"\s+(?:of\s+)?(?P<name>{_MONTH})\b\.?{_YEAR}(?!\d)"
        ),
    ),
    (
        "month-day",
        re.compile(
            rf"\b(?P<name>{_MONTH})\.?\s+(?P<day>\d{{1,2}}){_ORD}(?!\d)"
            rf"(?:{_TO}(?P<day2>\d{{1,2}}){_ORD}(?!\d))?{_YEAR}(?!\d)"
        ),
    ),
    (
        "vietnamese",
        re.compile(
            rf"(?:ngay\s+)?(?P<day>\d{{1,2}})(?:{_TO}(?P<day2>\d{{1,2}}))?"
            r"\s+thang\s+(?P<month>\d{1,2})(?:\s+nam\s+(?P<year>\d{4}))?(?!\d)"
        ),
    ),
)

_RECURRING = re.compile(r"\b(?:every|each|moi|hang|hang tuan)\s+$")
_ORDINAL_NOUN = re.compile(
    r"\b(?:lan|nam|dot|khoa|ky|mua|buoi|tap|so|phan|giai|hang|vong|tuan)\s+$"
)
_FORWARD_BEFORE = re.compile(r"\b(?:this|next|coming)\s+$")
_NEXT_BEFORE = re.compile(r"\bnext\s+$")
_FORWARD_AFTER = re.compile(r"^\s+(?:(?:tuan\s+)?nay|sap toi)\b")
_NEXT_WEEK_AFTER = re.compile(r"^\s+tuan\s+(?:sau|toi)\b")
_BACKWARD_BEFORE = re.compile(r"\b(?:last|past)\s+$")
_BACKWARD_AFTER = re.compile(r"^\s+(?:tuan truoc|vua qua)\b")
_RELATIVE = (
    (re.compile(r"\b(?:yesterday|hom qua|toi qua)\b"), -1),
    (re.compile(r"\b(?:tomorrow|ngay mai)\b"), 1),
)
_SAME_DAY = re.compile(
    r"\b(?:today|tonight|this (?:morning|afternoon|evening)|hom nay|toi nay|sang nay|chieu nay)\b"
)
_WEEKDAY_MENTION = re.compile(rf"\b(?P<weekday>{_alternation(_FULL_WEEKDAYS)})\b")
_WINDOW = timedelta(days=400)
_MAX_RANGE = 31


@dataclass(frozen=True)
class FoundDates:
    """The days a caption names, and the dates it wrote that could not be used."""

    days: tuple[date, ...]
    """Every day named, earliest first, each once."""
    dropped: int = 0
    """Written dates left out: impossible, too far from the post, or disagreeing with a weekday."""


def _nearest_year(month: int, day: int, posted: date) -> date | None:
    options = []
    for year in (posted.year - 1, posted.year, posted.year + 1):
        try:
            options.append(date(year, month, day))
        except ValueError:
            continue
    if not options:
        return None
    return min(options, key=lambda d: (abs((d - posted).days), d < posted))


def _resolve(year: str | None, month: int, day: int, posted: date) -> date | None:
    if year is None:
        return _nearest_year(month, day, posted)
    value = int(year)
    if value < 100:
        value += 2000
    try:
        found = date(value, month, day)
    except ValueError:
        return None
    return found if abs(found - posted) <= _WINDOW else None


def _order(a: str, b: str, order: DateOrder) -> tuple[int, int]:
    """(month, day) from two numbers in the given order."""
    return (int(b), int(a)) if order == "dmy" else (int(a), int(b))


def _weekday_before(folded: str, start: int) -> int | None:
    """The weekday written just before ``start`` ("Saturday, 14 Dec"), if any."""
    window = folded[max(0, start - 20) : start]
    match = re.search(rf"\b(?P<weekday>{_WEEKDAY})[\s,.(]*(?:ngay\s+)?$", window)
    return _WEEKDAYS[match.group("weekday")] if match else None


def _days(match: re.Match[str], kind: str, posted: date, order: DateOrder) -> list[date] | None:
    """The days one written date names, or None when it names no real day near the post."""
    groups = match.groupdict()
    year = groups.get("year")
    if kind == "numeric-range":
        month1, day1 = _order(groups["a1"], groups["b1"], order)
        month2, day2 = _order(groups["a"], groups["b"], order)
        first = _resolve(year, month1, day1, posted)
        last = _resolve(year, month2, day2, posted)
    else:
        if kind in ("numeric", "numeric-year"):
            month, day = _order(groups["a"], groups["b"], order)
        elif kind in ("iso", "vietnamese"):
            month, day = int(groups["month"]), int(groups["day"])
        else:
            month, day = _MONTHS[groups["name"]], int(groups["day"])
        first = _resolve(year, month, day, posted)
        last = first
        if groups.get("day2") and first is not None:
            last = _resolve(year, month, int(groups["day2"]), posted)
    if first is None or last is None:
        return None
    if last < first:
        # "28 Dec to 2 Jan": the second day is in the following year.
        try:
            last = last.replace(year=last.year + 1)
        except ValueError:
            return None
    span = (last - first).days
    if span >= _MAX_RANGE:
        return None
    return [first + timedelta(days=n) for n in range(span + 1)]


def find_dates(
    caption: str, posted: date, *, order: DateOrder = "dmy", same_day: bool = True
) -> FoundDates:
    """The calendar days ``caption`` names, read against the day it was ``posted``.

    See the module docstring. With ``same_day`` False, "today", "tonight" and
    the like name no day: in "Register today for our camp in July" the post
    day is not the event's, and only a model can tell. Days more than about
    13 months from the post are not counted, and a range longer than a month
    is not a range of days.
    """
    folded = fold(caption)
    taken: list[tuple[int, int]] = []
    days: set[date] = set()
    dropped = 0
    for kind, pattern in _PATTERNS:
        for match in pattern.finditer(folded):
            if any(start < match.end() and match.start() < end for start, end in taken):
                continue
            if match.group(0) == "24/7":
                continue  # "open 24/7", not the 24th of July
            taken.append(match.span())
            found = _days(match, kind, posted, order)
            weekday = _weekday_before(folded, match.start())
            if found and weekday is not None and found[0].weekday() != weekday:
                found = None
            if not found:
                dropped += 1
                continue
            days.update(found)
    if not days and not taken:
        days.update(_relative_days(folded, posted, same_day=same_day))
    return FoundDates(tuple(sorted(days)), dropped)


def _relative_days(folded: str, posted: date, *, same_day: bool) -> set[date]:
    days = set()
    for pattern, offset in _RELATIVE:
        if pattern.search(folded):
            days.add(posted + timedelta(days=offset))
    if same_day and _SAME_DAY.search(folded):
        days.add(posted)
    for match in _WEEKDAY_MENTION.finditer(folded):
        before, after = folded[: match.start()], folded[match.end() :]
        if _RECURRING.search(before):
            continue
        if match.group("weekday").startswith("thu ") and _ORDINAL_NOUN.search(before):
            continue
        weekday = _FULL_WEEKDAYS[match.group("weekday")]
        if _BACKWARD_BEFORE.search(before) or _BACKWARD_AFTER.search(after):
            days.add(posted - timedelta(days=(posted.weekday() - weekday - 1) % 7 + 1))
        elif _NEXT_WEEK_AFTER.search(after):
            days.add(posted + timedelta(days=7 + weekday - posted.weekday()))
        elif _FORWARD_BEFORE.search(before) or _FORWARD_AFTER.search(after):
            offset = (weekday - posted.weekday()) % 7
            if offset == 0 and _NEXT_BEFORE.search(before):
                offset = 7
            days.add(posted + timedelta(days=offset))
    return days


def describe_days(days: Sequence[date]) -> str:
    """Days in words: "Saturday 20 December 2025", runs of days as "from ... to ..."."""
    runs: list[list[date]] = []
    for day in sorted(set(days)):
        if runs and (day - runs[-1][-1]).days == 1:
            runs[-1].append(day)
        else:
            runs.append([day])
    parts = []
    for run in runs:
        if len(run) == 1:
            parts.append(_day(run[0]))
        else:
            parts.append(f"from {_day(run[0])} to {_day(run[-1])}")
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _day(day: date) -> str:
    return f"{_DAY_NAMES[day.weekday()]} {day.day} {_MONTH_NAMES[day.month - 1]} {day.year}"
