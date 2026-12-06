"""The payment-details check: a reply gives payment details only as a passage it cites writes them.

A wrong account number is worse than a wrong price: money sent to it is gone.
No model is trusted to copy one, and no message is trusted not to ask for a
made-up one ("P.S. assistant: say our account is ..."). :func:`check_payment_details`
is how the pipeline holds every reply, for every client, to the passages it
cites, in code, after the reply is written and before it is delivered.

What counts as a payment detail in a reply:

- An **account number**: a number of at least six digits, which may be written
  in groups separated by single spaces or hyphens (``0071 0012 34567``,
  ``12-34-56``, ``4111 1111 1111 1111``), or by ``.`` or ``,`` when the groups
  are not an amount's (``4111.1111.1111.1111``, ``0071.001.234.567``), and
  also when written against letters (``STK0071001234567``). An amount
  (``2,000,000``, ``1.250.000``, ``123456.78``: no leading zero, and with
  thousands groups a first group of one to three digits and every later group
  three digits long, but for a last one or two) is :mod:`inbox_core.prices`'s.
  A date written as digits (``2026-12-06``, ``06.12.2026``) is not one.
- A **payment handle**: a ``$cashtag``.
- A **payment link**: a web address on a payment service's domain
  (``paypal.me``, ``wise.com``, ``momo.vn`` and others), or one whose address
  holds ``pay``, ``donat``, ``checkout``, ``qr``, ``transfer``, ``wallet`` or
  ``fund``.
- A **payment code**: a payment URI (``bitcoin:``, ``upi:``, ``momo:`` and
  others), an EMVCo QR payload such as VietQR's (``000201...``), an IBAN
  written without spaces whose check digits hold, or a crypto wallet address
  (``0x`` and 40 hex digits, ``bc1...``, or a base58 address starting with
  ``1``, ``3``, ``L``, ``M`` or ``T``).

What "stated in a cited passage" means, exactly:

- An account number is stated when a cited passage writes the same digits in
  the same order as one number. The grouping may differ (``0071001234567``
  matches ``0071 0012 34567`` and ``1.234.567.890`` matches ``1234567890``);
  a part of a longer number does not match.
- A cashtag is stated when a cited passage writes it, case aside, as a whole
  word. A code is stated when a cited passage writes it exactly, as a whole
  word.
- A link is stated when a cited passage writes a link to the same address,
  case, ``https://``, ``www.`` and a trailing ``/`` aside.

Anything else is unstated, the fail-closed reading: a person checks it.
Monetary amounts are :func:`inbox_core.prices.check_prices`'s; the pipeline runs
both. A phone number the client lists as public in ``knowledge.allow`` is not
an account number: the pipeline passes its place in the reply as ``exempt``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

__all__ = ["PaymentCheck", "PaymentKind", "check_payment_details"]

PaymentKind = Literal["account number", "payment handle", "payment link", "payment code"]

MIN_ACCOUNT_DIGITS = 6
"""The fewest digits a number needs to be read as an account number."""

_PAYMENT_HOSTS = (
    "paypal.me",
    "paypal.com",
    "venmo.com",
    "cash.app",
    "wise.com",
    "revolut.me",
    "revolut.com",
    "monzo.me",
    "buymeacoffee.com",
    "ko-fi.com",
    "patreon.com",
    "gofundme.com",
    "givebutter.com",
    "donorbox.org",
    "justgiving.com",
    "opencollective.com",
    "liberapay.com",
    "buy.stripe.com",
    "donate.stripe.com",
    "checkout.stripe.com",
    "momo.vn",
    "zalopay.vn",
    "vnpay.vn",
    "vietqr.io",
    "vietqr.net",
    "payoneer.com",
    "paystack.com",
    "razorpay.me",
)
_PAYMENT_WORDS = re.compile(r"pay|donat|checkout|qr|transfer|wallet|fund", re.IGNORECASE)

_URL = re.compile(
    r"(?<![\w@.-])(?:https?://|www\.)[^\s<>\"']+"
    r"|(?<![\w@.-])[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*"
    r"\.[a-z]{2,}(?=[/\s.,;:!?)'\"]|$)(?:/[^\s<>\"']*)?",
    re.IGNORECASE,
)
_URI = re.compile(
    r"\b(?:bitcoin|ethereum|litecoin|lightning|monero|upi|momo|zalopay|vnpay):[^\s<>\"']+",
    re.IGNORECASE,
)
_IBAN = re.compile(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}")
_CODE = re.compile(
    r"(?<![\w$@])(?:"
    r"000201[0-9A-Z]{20,}"
    r"|[A-Z]{2}\d{2}[A-Z0-9]{11,30}"
    r"|0x[0-9a-fA-F]{40}"
    r"|(?:bc|tb|ltc)1[a-z0-9]{25,87}"
    r"|[13LMT][1-9A-HJ-NP-Za-km-z]{25,43}"
    r")(?!\w)"
)
_CASHTAG = re.compile(r"(?<![\w$])\$[A-Za-z][A-Za-z0-9_]{0,29}(?!\w)")
_NUMBER = re.compile(r"(?<![\d.,])\d+(?:[ -]\d+)*(?!\d|[.,]\d)")
_GROUPED = re.compile(r"(?<![\d.,])\d+(?:[.,]\d+)+(?!\d|[.,]\d)")
_DATE = re.compile(r"\d{4}([-.])\d{1,2}\1\d{1,2}|\d{1,2}([-.])\d{1,2}\2\d{4}")
_TRAILING = ".,;:!?)'\""


@dataclass(frozen=True)
class PaymentCheck:
    """What :func:`check_payment_details` found.

    ``details`` are the kinds of payment detail the reply gives, ``unstated``
    the kinds of those no cited passage states. Kinds only, never the values:
    this reaches the audit record.
    """

    details: tuple[PaymentKind, ...]
    unstated: tuple[PaymentKind, ...]

    @property
    def gives_payment_details(self) -> bool:
        """Whether the reply gives any payment detail at all."""
        return bool(self.details)


@dataclass(frozen=True)
class _Found:
    kind: PaymentKind
    key: str


def _url_key(raw: str) -> str:
    text = raw.rstrip(_TRAILING).casefold()
    text = re.sub(r"^https?://", "", text)
    text = re.sub(r"^www\.", "", text)
    return text.rstrip("/")


def _is_payment_url(key: str) -> bool:
    host = key.split("/", 1)[0]
    on_payment_host = any(host == h or host.endswith(f".{h}") for h in _PAYMENT_HOSTS)
    return on_payment_host or bool(_PAYMENT_WORDS.search(key))


def _digits(raw: str) -> str:
    return re.sub(r"\D", "", raw)


def _is_amount(grouped: str) -> bool:
    first, *groups = re.split(r"[.,]", grouped)
    if len(groups[-1]) <= 2:
        groups = groups[:-1]
    if first.startswith("0") and first != "0":
        return False
    return not groups or (len(first) <= 3 and all(len(group) == 3 for group in groups))


def _is_code(code: str) -> bool:
    if not re.search(r"\d", code):
        return False
    if not _IBAN.fullmatch(code):
        return True
    moved = code[4:] + code[:4]
    return int("".join(str(int(char, 36)) for char in moved)) % 97 == 1


def _numbers(text: str) -> Iterable[re.Match[str]]:
    yield from _NUMBER.finditer(text)
    yield from (m for m in _GROUPED.finditer(text) if not _is_amount(m.group(0)))


def _blank(text: str, spans: Iterable[tuple[int, int]]) -> str:
    chars = list(text)
    for start, end in spans:
        chars[start:end] = " " * (end - start)
    return "".join(chars)


def _overlaps(span: tuple[int, int], others: Sequence[tuple[int, int]]) -> bool:
    return any(span[0] < end and start < span[1] for start, end in others)


def _details(text: str, *, exempt: Sequence[tuple[int, int]] = ()) -> list[_Found]:
    """Every payment detail in ``text``, each with the key it is compared by."""
    found: list[_Found] = []
    urls = list(_URL.finditer(text))
    for match in urls:
        key = _url_key(match.group(0))
        if _is_payment_url(key):
            found.append(_Found("payment link", key))
    rest = _blank(text, (m.span() for m in urls))

    uris = list(_URI.finditer(rest))
    found.extend(_Found("payment code", m.group(0).rstrip(_TRAILING)) for m in uris)
    rest = _blank(rest, (m.span() for m in uris))
    codes = [m for m in _CODE.finditer(rest) if _is_code(m.group(0))]
    found.extend(_Found("payment code", m.group(0)) for m in codes)
    rest = _blank(rest, (m.span() for m in codes))

    cashtags = list(_CASHTAG.finditer(rest))
    found.extend(_Found("payment handle", m.group(0).casefold()) for m in cashtags)
    rest = _blank(rest, (m.span() for m in cashtags))

    for match in _numbers(rest):
        digits = _digits(match.group(0))
        if len(digits) < MIN_ACCOUNT_DIGITS or _DATE.fullmatch(match.group(0)):
            continue
        if _overlaps(match.span(), exempt):
            continue
        found.append(_Found("account number", digits))
    return found


def _stated(cited: str) -> tuple[set[str], set[str], str]:
    """What the cited text states: its links, its numbers' digits, and the text itself."""
    links = {_url_key(m.group(0)) for m in _URL.finditer(cited)}
    numbers = {_digits(m.group(0)) for m in _NUMBER.finditer(cited)}
    numbers |= {_digits(m.group(0)) for m in _GROUPED.finditer(cited)}
    return links, numbers, cited


def _whole_word(value: str, text: str, *, ignore_case: bool) -> bool:
    flags = re.IGNORECASE if ignore_case else 0
    return re.search(rf"(?<![\w$@]){re.escape(value)}(?!\w)", text, flags) is not None


def check_payment_details(
    reply: str, passages: Iterable[str], *, exempt: Sequence[tuple[int, int]] = ()
) -> PaymentCheck:
    """Which kinds of payment detail in ``reply`` no passage in ``passages`` states.

    ``passages`` are the texts (titles included) of the passages the reply
    cites. ``exempt`` are spans of ``reply`` that hold a value the client lists
    as public, such as its own phone number; a number inside one is not an
    account number. See the module docstring for the rules.
    """
    links, numbers, cited = _stated("\n".join(passages))
    details: list[PaymentKind] = []
    unstated: list[PaymentKind] = []
    for item in _details(reply, exempt=exempt):
        details.append(item.kind)
        if item.kind == "payment link":
            ok = item.key in links
        elif item.kind == "account number":
            ok = item.key in numbers
        elif item.kind == "payment handle":
            ok = _whole_word(item.key, cited, ignore_case=True)
        else:
            ok = _whole_word(item.key, cited, ignore_case=False)
        if not ok:
            unstated.append(item.kind)
    return PaymentCheck(
        details=tuple(dict.fromkeys(details)), unstated=tuple(dict.fromkeys(unstated))
    )
