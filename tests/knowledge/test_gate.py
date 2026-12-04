"""The secret gate fails closed, names where it tripped, and never prints the value."""

from __future__ import annotations

import pytest

from inbox_core.config import KnowledgePolicy
from inbox_core.knowledge import KnowledgeEntry
from inbox_core.knowledge.gate import Finding, GateError, check

POLICY = KnowledgePolicy(phone_regions=("VN", "US"))

# Built at run time so the repository's own secret scan never sees a key shape.
FAKE_AWS_KEY = "AKIA" + "Z" * 16
FAKE_GITHUB_TOKEN = "ghp_" + "a1" * 18


def entry(text: str, title: str = "Section") -> KnowledgeEntry:
    return KnowledgeEntry("site-0123456789", title, text)


def rules(text: str, policy: KnowledgePolicy = POLICY) -> list[str]:
    return [f.rule for f in check([entry(text)], {"site-0123456789": "site"}, policy)]


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        ("The padlock combination is 4-1-7-2.", "lock or access code"),
        ("Door code: 5521", "lock or access code"),
        ("The gate code is 90 21 33, press hash after.", "lock or access code"),
        ("Use PIN 4432 at the side door.", "lock or access code"),
        ("Wifi password: harbour2026", "password"),
        ("The password is on the fridge, it is: tidepool", "password"),
        ("Mật khẩu wifi: banhmi99", "password"),
        (f"key {FAKE_AWS_KEY}", "access key or token"),
        (f"token = {FAKE_GITHUB_TOKEN}", "access key or token"),
        ("-----BEGIN RSA PRIVATE KEY-----", "private key"),
        ("Email the coordinator at someone@example.org.", "email address"),
        ("Call the coordinator on 0912 345 678 if late.", "phone number"),
        ("Call the coordinator on (415) 555-0132 if late.", "phone number"),
        ("Call +44 20 7946 0958 from abroad.", "phone number"),
    ],
)
def test_a_secret_trips_its_rule(text: str, rule: str) -> None:
    assert rule in rules(text)


@pytest.mark.parametrize(
    "text",
    [
        "Classes run every Saturday from 9am to 11am for children aged 6 to 12.",
        "We hand out 230kg of rice a month and 199 vaccinations so far.",
        "Read our code of conduct before your first class in 2026.",
        "A combination of reading and games keeps the class lively.",
        "Học sinh từ 6 đến 15 tuổi, lớp học miễn phí.",
        "Lock the cupboard when you leave.",
    ],
)
def test_ordinary_public_text_passes(text: str) -> None:
    assert rules(text) == []


def test_a_finding_names_source_entry_and_rule_but_never_the_value() -> None:
    findings = check(
        [entry("Door code: 5521 and call 0912 345 678.", "Notice")],
        {"site-0123456789": "public-docs"},
        POLICY,
    )
    assert findings == [
        Finding("public-docs", "site-0123456789", "lock or access code"),
        Finding("public-docs", "site-0123456789", "phone number"),
    ]
    described = " ".join(f.describe() for f in findings)
    assert described == (
        "source 'public-docs', entry site-0123456789: lock or access code "
        "source 'public-docs', entry site-0123456789: phone number"
    )


def test_a_secret_in_the_title_is_never_printed() -> None:
    findings = check(
        [entry("Use it at the side entrance after six.", "Gate code 4821")],
        {"site-0123456789": "public-docs"},
        POLICY,
    )
    assert [f.rule for f in findings] == ["lock or access code"]
    assert "4821" not in findings[0].describe()
    assert "Gate code" not in findings[0].describe()


def test_allowed_public_values_pass_and_others_still_trip() -> None:
    policy = KnowledgePolicy(phone_regions=("VN",), allow=("hello@example.org", "+84 912 345 678"))
    assert rules("Write to HELLO@example.org or call 0912 345 678.", policy) == []
    assert rules("Write to someone@example.org.", policy) == ["email address"]
    assert rules("Call 0913 999 888.", policy) == ["phone number"]


def test_a_client_deny_pattern_trips_by_number() -> None:
    policy = KnowledgePolicy(deny=("(?i)staff room", "(?i)roster"))
    assert rules("The roster is in the staff room.", policy) == ["deny pattern 1", "deny pattern 2"]


def test_deny_patterns_also_match_text_typed_without_accents() -> None:
    policy = KnowledgePolicy(deny=("(?i)noi bo",))
    assert rules("Tài liệu nội bộ cho tình nguyện viên.", policy) == ["deny pattern 1"]


def test_with_no_regions_only_international_numbers_are_found() -> None:
    policy = KnowledgePolicy(phone_regions=())
    assert rules("Call 0912 345 678.", policy) == []
    assert rules("Call +84 912 345 678.", policy) == ["phone number"]


def test_titles_and_keywords_are_checked_too() -> None:
    tripped = KnowledgeEntry("x", "Call 0912 345 678", "Plain text.", ("someone@example.org",))
    found = check([tripped], {}, POLICY)
    assert [f.rule for f in found] == ["email address", "phone number"]
    assert found[0].source_id == "?"


def test_an_unknown_phone_region_stops_the_gate() -> None:
    with pytest.raises(GateError, match="XX"):
        check([entry("text")], {}, KnowledgePolicy(phone_regions=("XX",)))
