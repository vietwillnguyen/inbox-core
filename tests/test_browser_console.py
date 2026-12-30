"""The console's review of suggested answers in a real browser; skipped without Playwright."""

from __future__ import annotations

import pytest

pytest.importorskip("playwright.sync_api")


def test_an_administrator_reviews_suggested_answers_in_a_browser() -> None:
    from tests.browser_console import check_console

    assert check_console()


def test_an_administrator_edits_previews_and_publishes_quick_replies_in_a_browser() -> None:
    from tests.browser_console import check_quick_reply_editor

    assert check_quick_reply_editor()


def test_an_administrator_edits_two_pages_as_one_draft_and_publishes_it_in_a_browser() -> None:
    from tests.browser_console import check_pages

    assert check_pages()


def test_an_administrator_edits_the_assistant_page_with_a_live_preview_in_a_browser() -> None:
    from tests.browser_console import check_assistant_page

    assert check_assistant_page()


def test_an_administrator_tries_keeps_runs_and_publishes_tests_in_a_browser() -> None:
    from tests.browser_console import check_test_page

    assert check_test_page()


def test_an_administrator_runs_every_test_and_sees_the_last_run_after_a_reload() -> None:
    from tests.browser_console import check_test_run

    assert check_test_run()


def test_an_administrator_reads_and_edits_the_sources_on_the_knowledge_page_in_a_browser() -> None:
    from tests.browser_console import check_knowledge_page

    assert check_knowledge_page()


def test_an_administrator_turns_suggested_answers_on_and_off_in_a_browser() -> None:
    from tests.browser_console import check_suggestions_switch

    assert check_suggestions_switch()


def test_a_server_with_no_reader_key_shows_the_field_on_the_suggestions_card() -> None:
    from tests.browser_console import check_suggestions_key_field

    assert check_suggestions_key_field()


def test_an_administrator_sees_setup_steps_and_what_needs_them_on_home_in_a_browser() -> None:
    from tests.browser_console import check_home

    assert check_home()


def test_an_administrator_sets_each_inbox_and_who_is_told_in_a_browser() -> None:
    from tests.browser_console import check_channels

    assert check_channels()


def test_an_administrator_writes_edits_restores_and_exports_answers_in_a_browser() -> None:
    from tests.browser_console import check_answers_editor

    assert check_answers_editor()


def test_an_administrator_edits_and_removes_an_answer_of_the_organisations_file_in_a_browser() -> (
    None
):
    from tests.browser_console import check_file_answers

    assert check_file_answers()
