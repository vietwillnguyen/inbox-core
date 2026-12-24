"""A real browser on the real console: reviewing suggested answers, approved answers, the Overview.

Intent: INC-134's layout A. The service runs for real (SQLite store, the packaged console
assets, a fake Chatwoot behind it, no model); Chromium opens the console framed the way
Chatwoot frames it, signs in as an administrator and does what a reviewer does. Run by hand:

    uv run --with playwright python -m tests.browser_console

or through ``tests/test_browser_console.py``, which skips without Playwright and its Chromium
(``uv run --with playwright playwright install chromium``). ``BROWSER_CONSOLE_SHOTS`` names a
folder that gets a picture of each step; a failure leaves ``failure.png`` there.
"""

from __future__ import annotations

import os
import re
import socket
import sys
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import uvicorn

from inbox_core.chatwoot.service import create_app
from tests.chatwoot.conftest import Stack, build_stack
from tests.chatwoot.fake import ADMIN_TOKEN, AGENT_TOKEN, OTHER_AGENT_TOKEN
from tests.chatwoot.test_console_suggestions import made
from tests.suggestions.support import FakeAnswerBook, FakeSuggester

CHATWOOT_ORIGIN = "http://localhost:3910"
DEPOSIT = {
    "title": "Is there a deposit for a cargo bike?",
    "keywords": ("deposit", "bond"),
    "answer": "Yes, a deposit of 40 dollars is kept until the bike comes back.",
}


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@contextmanager
def running(tmp_path: Path, *, home: FakeAnswerBook | None) -> Iterator[tuple[Stack, str]]:
    """The service on a local port with two waiting suggestions; the first was asked twice."""
    port = free_port()
    origin = f"http://127.0.0.1:{port}"
    suggester = FakeSuggester()
    stack = build_stack(
        tmp_path,
        history_token=AGENT_TOKEN,
        suggester=suggester,
        answer_home=home,
        chatwoot_origin=CHATWOOT_ORIGIN,
        public_origin=origin,
    )
    made(stack, suggester, 20)
    made(stack, suggester, 21)
    made(stack, suggester, 22, **DEPOSIT)
    server = uvicorn.Server(
        uvicorn.Config(create_app(stack.parts.service), port=port, log_level="error")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    with socket.socket() as probe:
        for _ in range(100):
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                break
            threading.Event().wait(0.1)
    try:
        yield stack, origin
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        stack.parts.store.close()


def open_console(playwright: Any, origin: str, token: str) -> tuple[Any, Any, Any]:
    """Chromium with the console framed in a stand-in for Chatwoot's page, signed in."""
    browser = playwright.chromium.launch(
        args=["--disable-features=LocalNetworkAccessChecks,PrivateNetworkAccessForNavigations"]
    )
    page = browser.new_page(viewport={"width": 900, "height": 1100})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route(
        f"{CHATWOOT_ORIGIN}/**",
        lambda route: route.fulfill(
            content_type="text/html",
            body=f'<iframe id="console" src="{origin}/tab?console=1" '
            'style="width:860px;height:1060px;border:0"></iframe>',
        ),
    )
    page.goto(f"{CHATWOOT_ORIGIN}/app")
    inside = page.frame_locator("#console")
    inside.locator("#token").fill(token)
    inside.locator("#sign-in-button").click()
    return browser, page, inside


def figures_of(inside: Any) -> list[str]:
    """The Overview's gap figures as ``name value``, read from the text, not the capitals drawn."""
    cells = inside.locator("#overview-gaps div")
    return [
        f"{cell.locator('dt').text_content()} {cell.locator('dd').text_content()}"
        for cell in cells.all()
    ]


def check_console(shots: str | None = None) -> list[str]:
    """Drive the console as an administrator; raise AssertionError on the first thing wrong."""
    from playwright.sync_api import sync_playwright

    seen: list[str] = []

    def shot(page: Any, name: str) -> None:
        if shots:
            page.screenshot(path=f"{shots}/{name}.png")

    with sync_playwright() as playwright, tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        for name in ("without", "with", "agent"):
            (root / name).mkdir()
        # Before approved answers have a home: review, edit, try and reject work; Approve waits.
        with running(root / "without", home=None) as (stack, origin):
            browser, page, inside = open_console(playwright, origin, ADMIN_TOKEN)
            try:
                inside.locator("#view-overview").wait_for(state="visible", timeout=15000)
                inside.locator("#overview-gaps div").first.wait_for(timeout=15000)
                figures = figures_of(inside)
                assert figures == ["Gaps found 3", "Closed 0", "Waiting 2", "Used in replies -"], (
                    figures
                )
                shot(page, "1-overview-figures")
                seen.append(f"Overview figures: {figures}")

                inside.locator('[data-view="knowledge"]').click()
                cards = inside.locator("#suggestions-list .suggestion")
                cards.first.wait_for(timeout=15000)
                titles = [i.input_value() for i in inside.locator('[data-input="title"]').all()]
                assert titles == ["Do you rent out cargo bikes?", DEPOSIT["title"]], titles
                assert "2 times" in cards.first.locator('[data-field="kind"]').inner_text()
                assert inside.locator("#suggestions-count").inner_text() == "2 waiting"
                first = cards.nth(0)
                assert first.locator('[data-action="approve"]').is_disabled()
                hint = first.locator('[data-field="hint"]').inner_text()
                assert "no home" in hint, hint
                assert "No secrets or personal details" in first.inner_text()
                similar = first.locator(".checks--note").inner_text()
                assert re.search(r"Similar entry: TL-\d+ \S", similar), similar
                assert inside.locator("#answers").is_hidden()
                shot(page, "2-suggested-answers")
                seen.append("two suggestions, most asked first; Approve disabled with its reason")

                answer = first.locator('[data-input="answer"]')
                answer.fill("Yes, write to someone@example.com to rent a cargo bike.")
                assert first.locator('[data-action="try"]').is_disabled()
                first.locator('[data-action="save"]').click()
                inside.locator("#status.error").wait_for(timeout=15000)
                assert "failed a check" in inside.locator("#status").inner_text()
                assert first.locator('[data-action="save"]').is_visible()
                seen.append("an email address in an edit is refused with the rule, edits kept")
                answer.fill("Yes, cargo bikes rent for 45 dollars a day, bookable at the workshop.")
                first.locator('[data-action="save"]').click()
                inside.locator("#status.ok").wait_for(timeout=15000)
                assert "45 dollars" in cards.first.locator('[data-input="answer"]').input_value()
                assert cards.first.locator('[data-action="save"]').is_hidden()
                seen.append("a good edit saves and survives the reload of the list")

                writes = list(stack.chatwoot.writes)
                cards.first.locator('[data-action="try"]').click()
                reply = cards.first.locator('[data-field="trial-reply"]')
                reply.wait_for(timeout=30000)
                assert "45 dollars" in reply.inner_text()
                assert "A dry run" in cards.first.locator('[data-field="trial-note"]').inner_text()
                assert list(stack.chatwoot.writes) == writes
                assert inside.locator("#suggestions-count").inner_text() == "2 waiting"
                shot(page, "3-try-the-question")
                seen.append("Try the question shows the reply; nothing was posted; still waiting")

                cards.first.locator('[data-input="answer"]').fill("An edit not saved yet.")
                second = cards.nth(1)
                assert second.locator('[data-action="reject"]').is_disabled()
                second.locator('[data-input="reason"]').select_option("already_covered")
                second.locator('[data-action="reject"]').click()
                inside.locator("#suggestions-count", has_text="1 waiting").wait_for(timeout=15000)
                assert cards.count() == 1
                kept = cards.first.locator('[data-input="answer"]').input_value()
                assert kept == "An edit not saved yet.", kept
                assert cards.first.locator('[data-field="trial"]').is_visible()
                seen.append("Reject needs a reason, then the suggestion leaves the list")
                seen.append("rejecting one card keeps another card's unsaved edit and Try result")
            except Exception:
                if shots:
                    page.screenshot(path=f"{shots}/failure.png")
                raise
            finally:
                browser.close()

        # With a home (a stand-in): Approve works; the answer is listed with its uses; Remove.
        book = FakeAnswerBook()
        book.uses = {1: 4}
        book.used_total = 7
        with running(root / "with", home=book) as (stack, origin):
            browser, page, inside = open_console(playwright, origin, ADMIN_TOKEN)
            try:
                inside.locator('[data-view="knowledge"]').wait_for(timeout=15000)
                inside.locator('[data-view="knowledge"]').click()
                cards = inside.locator("#suggestions-list .suggestion")
                cards.first.wait_for(timeout=15000)
                approve = cards.first.locator('[data-action="approve"]')
                assert approve.is_enabled()
                approve.click()
                inside.locator("#answers-list .rows__item").first.wait_for(timeout=15000)
                row = inside.locator("#answers-list .rows__item").first.inner_text()
                assert "Do you rent out cargo bikes?" in row, row
                assert "used in 4 replies" in row, row
                assert inside.locator("#suggestions-count").inner_text() == "1 waiting"
                shot(page, "4-approved-answers")
                seen.append("Approve moves it under Approved answers with its use count")

                inside.locator('[data-view="overview"]').click()
                inside.locator("#overview-gaps div").first.wait_for(timeout=15000)
                figures = figures_of(inside)
                assert figures == ["Gaps found 3", "Closed 1", "Waiting 1", "Used in replies 7"], (
                    figures
                )
                shot(page, "5-overview-after-approve")
                seen.append(f"Overview after approving: {figures}")

                inside.locator('[data-view="knowledge"]').click()
                inside.locator('#answers-list button:has-text("Remove")').click()
                inside.locator("#answers-list .muted", has_text="None yet").wait_for(timeout=15000)
                assert not book.answers
                seen.append("Remove takes the answer out of use")
            except Exception:
                if shots:
                    page.screenshot(path=f"{shots}/failure.png")
                raise
            finally:
                browser.close()

        # An ordinary agent gets the administrators-only message and no suggestion.
        with running(root / "agent", home=None) as (stack, origin):
            browser, page, inside = open_console(playwright, origin, OTHER_AGENT_TOKEN)
            try:
                inside.locator("#not-admin").wait_for(state="visible", timeout=15000)
                assert inside.locator("#suggestions-list .suggestion").count() == 0
                shot(page, "6-agent-refused")
                seen.append("an agent who is not an administrator sees no suggestions")
            finally:
                browser.close()
    return seen


def main() -> int:
    for line in check_console(os.environ.get("BROWSER_CONSOLE_SHOTS")):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
