"""The checks an entry passes in code, each failing with a rule name and nothing else.

Intent: INC-134's plan - the knowledge gate, names taken out (caption removal plus the visitor's
and agents' names), every amount, date and link present in the person's reply, length and
language limits. A failure carries only the rule.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from inbox_core.suggestions import CheckedEntry, Failed, check_entry
from inbox_core.suggestions.checks import MAX_ANSWER, MAX_KEYWORDS, MAX_TITLE
from tests.helpers import bike_config
from tests.suggestions.support import REPLY, draft_of

TODAY = date(2026, 5, 1)
CONFIG = bike_config()


def check(draft_changes: dict[str, object] | None = None, **kwargs: object) -> CheckedEntry:
    values: dict[str, object] = {
        "config": CONFIG,
        "replies": (REPLY,),
        "names": ("Visitor Example", "Agent Example"),
        "today": TODAY,
    }
    values.update(kwargs)
    return check_entry(draft_of(**(draft_changes or {})), **values)  # type: ignore[arg-type]


def rule_of(draft_changes: dict[str, object], **kwargs: object) -> str:
    with pytest.raises(Failed) as failed:
        check(draft_changes, **kwargs)
    return failed.value.rule


def test_a_valid_entry_passes_with_its_text_intact() -> None:
    entry = check()
    assert entry.title == "Do you rent out cargo bikes?"
    assert "40 dollars" in entry.answer
    assert entry.expires_on is None


@pytest.mark.parametrize(
    "changes",
    [
        {"title": ""},
        {"title": "x" * (MAX_TITLE + 1)},
        {"keywords": ()},
        {"keywords": tuple(f"word{n}" for n in range(MAX_KEYWORDS + 1))},
        {"answer": "Yes."},
        {"answer": "y" * (MAX_ANSWER + 1)},
    ],
)
def test_text_outside_the_length_limits_fails_length(changes: dict[str, object]) -> None:
    assert rule_of(changes) == "length"


def test_a_language_the_client_does_not_list_fails_language() -> None:
    assert rule_of({"language": "fr"}) == "language"
    assert rule_of({"language": ""}) == "language"


def test_an_amount_the_person_did_not_write_fails_amount() -> None:
    assert (
        rule_of({"answer": "Yes, cargo bikes can be rented for 55 dollars a day at the workshop."})
        == "amount"
    )


def test_a_link_the_person_did_not_write_fails_link() -> None:
    answer = "Yes, cargo bikes can be rented for 40 dollars a day, see https://bikes.example/cargo."
    assert rule_of({"answer": answer}) == "link"
    assert check({"answer": answer}, replies=(REPLY + " https://bikes.example/cargo",))


def test_a_date_the_person_did_not_write_fails_date() -> None:
    answer = "Yes, cargo bikes can be rented for 40 dollars a day until 30 June 2026."
    assert rule_of({"answer": answer}) == "date"


def test_a_date_in_the_reply_is_kept_and_sets_when_the_entry_expires() -> None:
    reply = REPLY + " Rentals stop on 30 June 2026."
    entry = check(
        {"answer": "Yes, cargo bikes can be rented for 40 dollars a day until 30 June 2026."},
        replies=(reply,),
    )
    assert entry.expires_on == date(2026, 6, 30)


def test_the_knowledge_gate_refuses_an_email_address_in_the_answer() -> None:
    answer = "Yes, cargo bikes can be rented for 40 dollars a day; write to someone@example.com."
    assert rule_of({"answer": answer}, replies=(REPLY + " someone@example.com",)) == "secret"


def test_a_name_in_the_title_fails_and_one_in_the_answer_is_replaced() -> None:
    assert rule_of({"title": "Does Visitor Example rent cargo bikes?"}) == "names"
    entry = check(
        {"answer": "Yes, Agent Example said cargo bikes can be rented for 40 dollars a day."}
    )
    assert "Agent Example" not in entry.answer
    assert "[name]" in entry.answer


def test_an_administrators_edit_may_add_facts_and_needs_no_language() -> None:
    entry = check(
        {"answer": "Cargo bikes cost 55 dollars a day for members.", "language": ""},
        replies=(),
        names=(),
        facts_in_reply=False,
        require_language=False,
    )
    assert "55 dollars" in entry.answer


def test_a_failure_names_the_rule_and_holds_no_text() -> None:
    with pytest.raises(Failed) as failed:
        check({"answer": "Yes, cargo bikes can be rented for 55 dollars a day at the workshop."})
    assert str(failed.value) == "amount"
    assert "dollars" not in repr(failed.value)


@pytest.mark.parametrize("figure", ["A$12", "SGD 77", "55p", "¥500", "₹300", "19 EUR"])
def test_an_amount_in_any_currency_the_person_did_not_write_fails_amount(figure: str) -> None:
    answer = f"Yes, cargo bikes can be rented for {figure} at the workshop this weekend."
    assert rule_of({"answer": answer}) == "amount"
    assert check({"answer": answer}, replies=(f"We rent them for {figure}.",))


@pytest.mark.parametrize("domain", ["example.co.uk", "example.app", "bikes.example.dev/rent"])
def test_a_bare_domain_the_person_did_not_write_fails_link(domain: str) -> None:
    answer = f"Yes, cargo bikes can be rented for 40 dollars a day, see {domain} for more."
    assert rule_of({"answer": answer}) == "link"
    assert check({"answer": answer}, replies=(f"{REPLY} See {domain}",))


def _client_toml(tail: str) -> str:
    return (
        '[organisation]\nname = "Example Bike Workshop"\nsummary = "a made-up repair workshop"\n'
        '[triage]\nconfidence_threshold = 0.6\nfallback_category = "other"\n'
        '[triage.languages]\nen = "English"\n'
        '[[triage.categories]]\nname = "other"\ndescription = "anything"\n' + tail
    )


def test_a_client_writes_no_suggestions_unless_its_config_says_so(tmp_path: Path) -> None:
    from inbox_core.config import SuggestionsPolicy, load_config

    path = tmp_path / "client.toml"
    path.write_text(_client_toml(""), encoding="utf-8")
    assert load_config(path).suggestions == SuggestionsPolicy(enabled=False)
    path.write_text(_client_toml("[suggestions]\nenabled = true\n"), encoding="utf-8")
    assert load_config(path).suggestions == SuggestionsPolicy(enabled=True)


@pytest.mark.parametrize("value", ['"yes"', "1"])
def test_the_suggestions_switch_must_be_true_or_false(tmp_path: Path, value: str) -> None:
    from inbox_core.config import ConfigError, load_config

    path = tmp_path / "client.toml"
    path.write_text(_client_toml(f"[suggestions]\nenabled = {value}\n"), encoding="utf-8")
    with pytest.raises(ConfigError, match=r"suggestions\.enabled"):
        load_config(path)


def test_a_price_with_a_currency_code_survives_name_removal() -> None:
    answer = "Yes, cargo bikes can be rented for SGD 77 a day at the workshop this weekend."
    entry = check({"answer": answer}, replies=("We rent them for SGD 77 a day.",))
    assert "SGD 77" in entry.answer
    assert "[name]" not in entry.answer
