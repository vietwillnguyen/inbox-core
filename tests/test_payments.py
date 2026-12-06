"""The payment-details check: account numbers, cashtags, links and codes as cited text states them.

Made-up numbers, cashtags and addresses only.
"""

from __future__ import annotations

import pytest

from inbox_core.payments import check_payment_details

PASSAGE = (
    "How to give money\n"
    "From inside Larkspur, transfer to Example Mutual Bank, account number 0071 0012 34567.\n"
    "From outside Larkspur, give by card through https://larkspur-pantry.example/donate.\n"
    "Give at $larkspurpantry. Sort code 12-34-56.\n"
    "Bitcoin: bc1qexample0larkspur0pantry0address0000"
)


def unstated(reply: str, *passages: str) -> tuple[str, ...]:
    return check_payment_details(reply, passages or (PASSAGE,)).unstated


class TestAccountNumbers:
    @pytest.mark.parametrize(
        "reply",
        [
            "Transfer to account number 0071 0012 34567.",
            "Transfer to account number 0071001234567.",
            "Transfer to 0071-0012-34567, please.",
            "The sort code is 12-34-56.",
        ],
    )
    def test_the_cited_number_in_any_grouping_is_stated(self, reply: str) -> None:
        assert unstated(reply) == ()
        assert check_payment_details(reply, [PASSAGE]).details == ("account number",)

    @pytest.mark.parametrize(
        "reply",
        [
            "Transfer to account 9988 7766 5544 33.",
            "Transfer to account 0071 0012 34568.",
            # A part of the cited number is not the cited number.
            "Transfer to account 0012 34567.",
            "Card 4111 1111 1111 1111 works too.",
            "Use sort code 65-43-21.",
            # Grouped with "." or ",", whatever the shape.
            "Card 4111.1111.1111.1111 works too.",
            "Transfer to 9988.7766.5544.33.",
            "Send to 9988,7766,5544.",
            "Transfer to 0099.001.234.567.",
            "Card 4111,111,111,111,111 works.",
            "Transfer to 9988.776.655.443.",
            "Transfer to account 123.456.789 at Vietcombank.",
            # A large figure the sources do not state.
            "We need 2,000,000 grains of rice.",
            "It costs 1.250.000đ.",
            "We raised 123456.78 last year.",
            # Written against letters, as in a transfer note.
            "Transfer to STK9988776655443.",
        ],
    )
    def test_any_other_number_is_unstated(self, reply: str) -> None:
        assert unstated(reply) == ("account number",)

    @pytest.mark.parametrize(
        "reply",
        [
            "We open at 9am, 6 days a week.",
            "Since 2019 we have helped 400 families.",
            "A week of groceries is £15.",
            "The next drive is on 2026-12-06.",
            "The next drive is on 06-12-2026.",
            "The next drive is on 06.12.2026.",
            "Call 12345 if lost.",
            # A range is two numbers, not one.
            "We have helped from 2019-2026.",
            "We feed 100-200 families a week.",
        ],
    )
    def test_short_numbers_and_dates_are_not_account_numbers(self, reply: str) -> None:
        assert check_payment_details(reply, [""]).details == ()

    @pytest.mark.parametrize(
        "reply", ["Transfer to 1234567890.", "Transfer to 1234 567 890.", "Note STK1234567890."]
    )
    def test_a_number_cited_as_an_amount_is_grouped_is_stated(self, reply: str) -> None:
        assert unstated(reply, "Account: 1.234.567.890") == ()

    @pytest.mark.parametrize("reply", ["We raised 1.250.000 last year.", "We raised 1,250,000."])
    def test_a_large_figure_the_cited_passage_states_is_stated(self, reply: str) -> None:
        assert unstated(reply, "Last year we raised 1.250.000 for the pantry.") == ()

    @pytest.mark.parametrize(
        ("reply", "passage"),
        [
            ("Transfer to 0071001234567.", "Transfer to account 0071-001234567."),
            ("Transfer to 0071 001234567.", "Transfer to account 0071-001234567."),
            ("Transfer to 0071-001234567.", "Transfer to account 0071 0012 34567."),
        ],
    )
    def test_a_number_with_one_hyphen_is_stated_in_any_grouping(
        self, reply: str, passage: str
    ) -> None:
        assert unstated(reply, passage) == ()

    def test_an_exempt_span_is_skipped(self) -> None:
        reply = "Call us on 020 7946 0958."
        start = reply.index("020")
        assert unstated(reply, "") == ("account number",)
        found = check_payment_details(reply, [""], exempt=[(start, start + 13)])
        assert found.unstated == ()


class TestHandlesLinksAndCodes:
    def test_a_cited_cashtag_is_stated_case_aside(self) -> None:
        assert unstated("Send it to $LarkspurPantry.") == ()

    def test_any_other_cashtag_is_unstated(self) -> None:
        assert unstated("Send it to $larkspurfund.") == ("payment handle",)

    @pytest.mark.parametrize(
        "reply", ["Follow @larkspur-relief for news.", "Write to give@larkspur-pantry.example."]
    )
    def test_a_social_handle_or_email_address_is_not_a_payment_detail(self, reply: str) -> None:
        assert check_payment_details(reply, [""]).details == ()

    @pytest.mark.parametrize(
        "reply",
        [
            "Give at https://larkspur-pantry.example/donate",
            "Give at larkspur-pantry.example/donate/.",
            "Give at HTTPS://www.Larkspur-Pantry.example/donate",
        ],
    )
    def test_a_cited_link_is_stated(self, reply: str) -> None:
        assert unstated(reply) == ()
        assert check_payment_details(reply, [PASSAGE]).details == ("payment link",)

    @pytest.mark.parametrize(
        "reply",
        [
            "Give at paypal.me/larkspur-relief.",
            "Give at https://larkspur-pantry.example/donate-now",
            "Give at https://larkspur-relief.example/pay",
            "Use https://buy.stripe.com/test_abc123.",
        ],
    )
    def test_any_other_payment_link_is_unstated(self, reply: str) -> None:
        assert unstated(reply) == ("payment link",)

    def test_a_link_that_is_not_about_payment_is_not_checked(self) -> None:
        found = check_payment_details("See https://larkspur-pantry.example/hours.", [""])
        assert found.details == ()

    def test_a_cited_code_is_stated_and_any_other_is_not(self) -> None:
        assert unstated("Send bitcoin to bc1qexample0larkspur0pantry0address0000.") == ()
        assert unstated("Send bitcoin to bc1qexample0larkspur0pantry0address0001.") == (
            "payment code",
        )

    @pytest.mark.parametrize(
        "reply",
        [
            "Scan 00020101021238570010A00000072701270006970436011300710001234560208QRIBFTTA5303704",
            "Pay with upi://pay?pa=larkspur@examplebank",
            "Pay with momo:0123456789",
            "Transfer to IBAN GB33BUKB20201555555555.",
            "Send ether to 0x52908400098527886E0F7030069857D2E4169EE7.",
            "Send bitcoin to 1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2.",
        ],
    )
    def test_qr_payloads_uris_ibans_and_wallets_are_codes(self, reply: str) -> None:
        assert unstated(reply) == ("payment code",)

    @pytest.mark.parametrize(
        "reply",
        [
            "Your reference is orderLARKSPURpantryABCDEFGH42.",
            # IBAN-shaped, but its check digits do not hold.
            "Our order ref is AB12CDEFGHIJKLMN.",
        ],
    )
    def test_a_long_run_that_is_not_account_shaped_is_not_a_code(self, reply: str) -> None:
        assert check_payment_details(reply, [""]).details == ()

    def test_the_kinds_are_reported_never_the_values(self) -> None:
        found = check_payment_details(
            "Account 9988 7766 5544 33, or paypal.me/larkspur-relief, or $larkspurfund.", [""]
        )
        assert set(found.unstated) == {"account number", "payment link", "payment handle"}
        assert all("9988" not in kind and "paypal" not in kind for kind in found.unstated)


def test_a_reply_without_payment_details_passes() -> None:
    found = check_payment_details("We are open on Wednesdays from 4pm to 7pm.", [""])
    assert (found.details, found.unstated, found.gives_payment_details) == ((), (), False)
