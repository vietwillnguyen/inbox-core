"""The console's review of suggested answers in a real browser; skipped without Playwright."""

from __future__ import annotations

import pytest

pytest.importorskip("playwright.sync_api")


def test_an_administrator_reviews_suggested_answers_in_a_browser() -> None:
    from tests.browser_console import check_console

    assert check_console()
