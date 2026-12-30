"""The post-checks every reply passes, as outcomes an audit or eval record can carry."""

from __future__ import annotations

from inbox_core.checks import check_reply
from inbox_core.handlers import Source
from inbox_core.triage import TriageDecision
from tests.helpers import bike_config

CONFIG = bike_config()
PRICES = Source("KB-05", "Prices", 3.0, passage="Prices\nA tune-up costs $45.")
PAY = Source("KB-06", "Paying", 3.0, passage="Paying\nPay by cashtag $ExampleBikes.")


def decision(*, money: bool = False) -> TriageDecision:
    return TriageDecision("faq", "en", 0.9, False, money, "test", tier="auto_answer")


def outcomes(text: str, *sources: Source) -> tuple[str, ...]:
    return check_reply(text, sources, decision(), CONFIG).outcomes


def test_a_reply_with_neither_is_none_for_both() -> None:
    assert outcomes("We open at nine.", PRICES) == ("payments:none", "prices:none")


def test_a_cited_price_is_stated_and_any_other_is_unstated() -> None:
    assert outcomes("A tune-up costs $45.", PRICES) == ("payments:none", "prices:stated")
    assert outcomes("A tune-up costs $60.", PRICES) == ("payments:none", "prices:unstated")


def test_a_cited_payment_handle_is_stated_and_any_other_is_unstated() -> None:
    assert outcomes("Pay $ExampleBikes.", PAY)[0] == "payments:stated"
    assert outcomes("Pay $SomeoneElse.", PAY)[0] == "payments:unstated"


def test_the_outcomes_carry_no_figures_or_values() -> None:
    joined = " ".join(outcomes("Pay $SomeoneElse 60 dollars, a tune-up is $60.", PAY))
    assert "60" not in joined
    assert "SomeoneElse" not in joined


def test_a_price_question_is_reported() -> None:
    policy_config = bike_config(prices="published_prices_only")
    asked = TriageDecision(
        "faq", "en", 0.9, False, True, "test", tier="auto_answer", asks_listed_price=True
    )
    assert check_reply("It is $45.", (PRICES,), asked, policy_config).price_question is True
    assert check_reply("It is $45.", (PRICES,), decision(), CONFIG).price_question is False


def test_strict_reads_a_bare_number_as_a_price_even_with_no_price_question() -> None:
    # Intent: an on-request draft has no price-question flag, so it applies the strict rule.
    plain = check_reply("It is 99.", (PRICES,), decision(), CONFIG)
    strict = check_reply("It is 99.", (PRICES,), decision(), CONFIG, strict=True)
    assert plain.prices.unstated == ()
    assert strict.prices.unstated == ("99",)
