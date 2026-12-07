"""De-identifying captions and reading their dates. Every caption here is made up."""

from __future__ import annotations

from datetime import date

import pytest

from inbox_core.knowledge.captions import (
    NAME,
    FoundDates,
    deidentify,
    describe_days,
    find_dates,
)

ORG = "Made-up Hearts"


def clean(text: str, *keep: str) -> str:
    return deidentify(text, keep=(ORG, *keep), phone_regions=("VN", "US"))


class TestContactDetails:
    def test_links_emails_phones_handles_and_hashtags_go(self) -> None:
        text = clean(
            "Sign up at https://forms.example/abc or www.example.org/join, write to "
            "team@example.org, or call +84 905 123 456 or (202) 555-0143. "
            "Thanks @someone.here! #volunteer #MadeUpHearts"
        )
        for gone in ("forms.example", "example.org", "team@", "905", "555", "@someone", "#"):
            assert gone not in text
        assert text.startswith("Sign up at")
        assert f"Thanks {NAME}!" in text

    def test_a_bare_domain_goes(self) -> None:
        assert "forms.gle" not in clean("Register: forms.gle/xyz today")

    def test_a_long_run_of_digits_goes_but_dates_stay(self) -> None:
        text = clean("Ring 0905123456. Class on 14/12/2025 and 2025-12-20.")
        assert "0905123456" not in text
        assert "14/12/2025" in text
        assert "2025-12-20" in text


class TestNames:
    @pytest.mark.parametrize(
        ("caption", "expected"),
        [
            (
                "Huge thanks to Anna, Tom and Minh for organising!",
                f"Huge thanks to {NAME} for organising!",
            ),
            ("Sarah taught the kids today.", f"{NAME} taught the kids today."),
            ("Mr. Smith and Mrs Jones gave a talk.", f"Mr. {NAME} and Mrs {NAME} gave a talk."),
            ("Teacher Anna's class made lanterns.", f"Teacher {NAME} class made lanterns."),
            ("HAPPY BIRTHDAY SARAH", f"HAPPY BIRTHDAY {NAME}"),
            (
                "Cảm ơn cô Lan và thầy Nam đã đến!",
                f"Cảm ơn cô {NAME} và thầy {NAME} đã đến!",
            ),
            ("Nguyễn Văn An đã giúp rất nhiều.", f"{NAME} đã giúp rất nhiều."),
            ("Hôm nay bạn Thu dạy tiếng Anh.", f"Hôm nay bạn {NAME} dạy tiếng Anh."),
            ("- Mai\n- Hoa", f"- {NAME}\n- {NAME}"),
        ],
    )
    def test_personal_names_become_one_placeholder(self, caption: str, expected: str) -> None:
        assert clean(caption) == expected

    @pytest.mark.parametrize(
        "caption",
        [
            "Join us this Saturday 13 December for our Christmas Party!",
            "Our Mid-Autumn Festival (Trung Thu) is on Sunday.",
            "Father's Day picnic at the park. WE ARE HIRING VOLUNTEERS!",
            "Made-up Hearts runs English classes in Việt Nam and Đà Nẵng.",
            "MADE-UP HEARTS: Open Day, Thứ Bảy và Chủ Nhật.",
            "I hope you can come. Classes run every Saturday 9am-11am.",
        ],
    )
    def test_common_calendar_and_kept_words_stay(self, caption: str) -> None:
        assert clean(caption) == caption

    def test_the_clients_words_are_kept_ignoring_case_and_accents(self) -> None:
        caption = "Meet us at Riverside Hall, near Bến Thành."
        assert clean(caption) == f"Meet us at {NAME}, near {NAME}."
        assert clean(caption, "Riverside Hall", "Ben Thanh") == caption

    def test_a_weekday_word_after_thu_stays_but_the_given_name_goes(self) -> None:
        assert clean("Lớp học thứ Năm. Cảm ơn Năm và Thu!").startswith("Lớp học thứ Năm.")
        assert clean("Cảm ơn Thu!") == f"Cảm ơn {NAME}!"

    def test_a_caption_that_is_only_contact_details_becomes_empty(self) -> None:
        assert clean("#tbt #love https://example.org") == ""

    def test_a_heading_line_cannot_start_a_new_entry(self) -> None:
        assert clean("## Saturday\n# Classes") == "Saturday\nClasses"


POSTED = date(2025, 12, 1)  # a Monday


class TestDates:
    @pytest.mark.parametrize(
        ("caption", "days"),
        [
            ("Join us on 13 December!", [date(2025, 12, 13)]),
            ("Join us on Saturday 13th Dec.", [date(2025, 12, 13)]),
            ("Join us December 13, 2025.", [date(2025, 12, 13)]),
            ("Class on 13/12.", [date(2025, 12, 13)]),
            ("Class on 13.12.2025 and 2025-12-20", [date(2025, 12, 13), date(2025, 12, 20)]),
            ("Camp 13-15 December", [date(2025, 12, 13), date(2025, 12, 14), date(2025, 12, 15)]),
            ("Camp from 13/12 to 14/12", [date(2025, 12, 13), date(2025, 12, 14)]),
            ("Lớp học ngày 14 tháng 12 năm 2025", [date(2025, 12, 14)]),
            ("Hẹn gặp lại vào thứ Bảy, 13/12.", [date(2025, 12, 13)]),
            ("Thank you for coming on 2 November", [date(2025, 11, 2)]),
            ("See you on 5 January", [date(2026, 1, 5)]),
            ("Party tonight!", [POSTED]),
            ("Hôm nay các em học vẽ", [POSTED]),
            ("Picnic tomorrow", [date(2025, 12, 2)]),
            ("Picnic this Saturday", [date(2025, 12, 6)]),
            ("Picnic thứ Bảy này", [date(2025, 12, 6)]),
            ("Picnic next Saturday", [date(2025, 12, 6)]),
            ("Picnic thứ Bảy tuần sau", [date(2025, 12, 13)]),
            ("Picnic thứ Bảy tuần tới", [date(2025, 12, 13)]),
            ("Thanks for coming last Saturday!", [date(2025, 11, 29)]),
            ("Cảm ơn mọi người đã đến thứ Bảy tuần trước", [date(2025, 11, 29)]),
            ("Last Monday we planted trees", [date(2025, 11, 24)]),
            ("Hôm qua các em học vẽ", [date(2025, 11, 30)]),
        ],
    )
    def test_the_days_a_caption_names(self, caption: str, days: list[date]) -> None:
        assert list(find_dates(caption, POSTED).days) == days

    @pytest.mark.parametrize(
        ("caption", "days"),
        [
            ("Register today for our summer camp in July!", []),
            ("Party tonight!", []),
            ("Hôm nay các em học vẽ", []),
            ("Thanks for coming this morning", []),
            ("Picnic tomorrow", [date(2025, 12, 2)]),
            ("Hôm qua các em học vẽ", [date(2025, 11, 30)]),
            ("Party tonight, 13 December!", [date(2025, 12, 13)]),
        ],
    )
    def test_without_same_day_words_today_names_no_day(
        self, caption: str, days: list[date]
    ) -> None:
        assert list(find_dates(caption, POSTED, same_day=False).days) == days

    @pytest.mark.parametrize(
        "caption",
        [
            "Classes every Saturday and each Sunday",
            "Lớp học mỗi thứ Bảy",
            "Ngày hội lần thứ 5 sắp tới, mời các bạn tham gia!",
            "Lớp học lần thứ hai tuần sau",
            "Đây là năm thứ ba này chúng tôi tổ chức",
            "Open 24/7",
            "We enjoyed the sun and sat together on Saturdays",
            "Founded in 2019",
            "Version 3.10.12",
        ],
    )
    def test_what_is_not_a_day(self, caption: str) -> None:
        assert find_dates(caption, POSTED).days == ()

    @pytest.mark.parametrize(
        ("caption", "posted"),
        [
            (
                "Thank you to everyone who came to our Christmas party last Saturday!",
                date(2025, 12, 21),
            ),
            ("Our kids loved the beach trip on Sunday.", date(2025, 12, 22)),
            ("Cảm ơn các em đã đến thứ Bảy tối", date(2025, 12, 7)),
        ],
    )
    def test_a_recap_never_names_a_day_after_the_post(self, caption: str, posted: date) -> None:
        assert all(day <= posted for day in find_dates(caption, posted).days)

    def test_next_weekday_posted_on_that_weekday_is_a_week_later(self) -> None:
        saturday = date(2025, 12, 6)
        assert find_dates("Join us next Saturday!", saturday).days == (date(2025, 12, 13),)

    def test_a_weekday_that_disagrees_with_its_date_drops_the_date(self) -> None:
        assert find_dates("Friday 13 December: workshop", POSTED) == FoundDates((), dropped=1)

    def test_an_impossible_date_is_dropped_and_counted(self) -> None:
        found = find_dates("See you 31/02 and 30/12", POSTED)
        assert found.days == (date(2025, 12, 30),)
        assert found.dropped == 1

    def test_a_written_date_wins_over_relative_words(self) -> None:
        assert find_dates("Today we planned the 20 December fair", POSTED).days == (
            date(2025, 12, 20),
        )

    def test_numeric_dates_follow_the_configured_order(self) -> None:
        # 12 June: the nearer one, 2025's, though it is in the past.
        assert find_dates("Class on 12/6", POSTED).days == (date(2025, 6, 12),)
        assert find_dates("Class on 12/6", POSTED, order="mdy").days == (date(2025, 12, 6),)

    def test_a_date_far_from_the_post_is_not_counted(self) -> None:
        found = find_dates("Back on 13/12/2030", POSTED)
        assert (found.days, found.dropped) == ((), 1)

    def test_a_range_over_a_year_end_is_read_forward(self) -> None:
        assert find_dates("Closed 31 Dec - 2 Jan", POSTED).days == (
            date(2025, 12, 31),
            date(2026, 1, 2),
        )
        assert find_dates("Camp 30/12 - 2/1", POSTED).days == (
            date(2025, 12, 30),
            date(2025, 12, 31),
            date(2026, 1, 1),
            date(2026, 1, 2),
        )


def test_days_are_described_in_words_with_runs() -> None:
    assert describe_days([date(2025, 12, 13)]) == "Saturday 13 December 2025"
    assert describe_days([date(2025, 12, 15), date(2025, 12, 13), date(2025, 12, 14)]) == (
        "from Saturday 13 December 2025 to Monday 15 December 2025"
    )
    assert describe_days([date(2025, 12, 13), date(2025, 12, 20)]) == (
        "Saturday 13 December 2025 and Saturday 20 December 2025"
    )
