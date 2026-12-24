"""A real browser on the real console: reviewing suggested answers and the Overview.

Intent: INC-134's layout A, including the approved answers below the review list with their
use counts and Remove, and the Overview's Used in replies figure. The service runs for real
(SQLite store, the packaged console assets, a fake Chatwoot behind it, no model); Chromium opens
the console framed the way Chatwoot frames it, signs in as an administrator and does what a
reviewer does. Run by hand:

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

import httpx
import uvicorn

from inbox_core.chatwoot.service import create_app
from tests.chatwoot.conftest import Stack, build_stack
from tests.chatwoot.fake import ADMIN_TOKEN, AGENT_TOKEN, OTHER_AGENT_TOKEN
from tests.chatwoot.test_console_suggestions import CARGO_ANSWER, made
from tests.suggestions.support import FakeSuggester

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
def running(tmp_path: Path) -> Iterator[tuple[Stack, str]]:
    """The service on a local port with two waiting suggestions; the first was asked twice."""
    port = free_port()
    origin = f"http://127.0.0.1:{port}"
    suggester = FakeSuggester()
    stack = build_stack(
        tmp_path,
        history_token=AGENT_TOKEN,
        suggester=suggester,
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


def answer_rows(inside: Any) -> list[str]:
    """Each approved answer's row as ``title | details``, as the administrator reads it."""
    rows = inside.locator("#answers-list .answer")
    return [
        f"{row.locator('[data-field=title]').inner_text()} | "
        f"{row.locator('[data-field=details]').inner_text()}"
        for row in rows.all()
    ]


def reopen(inside: Any, view: str, drawn: str) -> None:
    """Switch to a view the console drew before, emptying the ``drawn`` element first.

    The tab shows the earlier render at once, so a wait on ``drawn`` could otherwise return before
    the view's reload lands, and the next step would race that reload.
    """
    inside.locator(drawn).evaluate("node => node.replaceChildren()")
    inside.locator(f'[data-view="{view}"]').click()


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
        # Review, edit, try and reject; the second block approves into the service's own answers.
        with running(root / "without") as (stack, origin):
            browser, page, inside = open_console(playwright, origin, ADMIN_TOKEN)
            try:
                inside.locator("#view-overview").wait_for(state="visible", timeout=15000)
                inside.locator("#overview-gaps div").first.wait_for(timeout=15000)
                figures = figures_of(inside)
                assert figures == ["Gaps found 3", "Closed 0", "Waiting 2", "Used in replies 0"], (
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
                assert first.locator('[data-action="approve"]').is_enabled()
                assert "No secrets or personal details" in first.inner_text()
                similar = first.locator(".checks--note").inner_text()
                assert re.search(r"Similar entry: TL-\d+ \S", similar), similar
                shot(page, "2-suggested-answers")
                seen.append("two suggestions, most asked first; Approve enabled")
                inside.locator("#answers").wait_for(state="visible", timeout=15000)
                assert inside.locator("#answers-count").inner_text() == "0 live"
                assert "No answers are approved yet" in inside.locator("#answers-note").inner_text()
                assert inside.locator("#answers-list .answer").count() == 0
                seen.append("the approved answers section says none are approved yet")

                answer = first.locator('[data-input="answer"]')
                answer.fill("Yes, write to someone@example.com to rent a cargo bike.")
                assert first.locator('[data-action="try"]').is_disabled()
                first.locator('[data-action="save"]').click()
                inside.locator("#status.error").wait_for(timeout=15000)
                assert "knowledge gate refuses" in inside.locator("#status").inner_text()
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

        # Approve saves the answer in the service and the suggestion leaves the list.
        with running(root / "with") as (stack, origin):
            browser, page, inside = open_console(playwright, origin, ADMIN_TOKEN)
            try:
                inside.locator('[data-view="knowledge"]').wait_for(timeout=15000)
                inside.locator('[data-view="knowledge"]').click()
                cards = inside.locator("#suggestions-list .suggestion")
                cards.first.wait_for(timeout=15000)
                approve = cards.first.locator('[data-action="approve"]')
                assert approve.is_enabled()
                # An unsaved edit still holds Approve back until it is saved.
                original = cards.first.locator('[data-input="answer"]').input_value()
                cards.first.locator('[data-input="answer"]').fill(original + " Edited.")
                assert approve.is_disabled()
                assert (
                    "Save your changes first"
                    in cards.first.locator('[data-field="hint"]').inner_text()
                )
                cards.first.locator('[data-input="answer"]').fill(original)
                assert approve.is_enabled()
                seen.append("an unsaved edit holds Approve back until it is saved")

                # Ten trials already used this minute: the eleventh is refused in words.
                service = stack.parts.service
                with service._lock:
                    service._trials.extend([service._clock()] * 10)
                cards.first.locator('[data-action="try"]').click()
                inside.locator("#status.error").wait_for(timeout=15000)
                assert "Too many trials" in inside.locator("#status").inner_text()
                assert cards.first.locator('[data-field="trial-reply"]').is_hidden()
                seen.append("an eleventh trial in a minute is refused with its reason")
                approve.click()
                inside.locator("#suggestions-count", has_text="1 waiting").wait_for(timeout=15000)
                same = {"Origin": origin}
                signed = httpx.post(
                    f"{origin}/tab/session", json={"chatwoot_token": ADMIN_TOKEN}, headers=same
                )
                session = {"Authorization": f"Bearer {signed.json()['session_token']}", **same}
                answers = f"{origin}/tab/assistant/answers"
                kept = httpx.get(answers, headers=session).json()
                assert [a["title"] for a in kept["answers"]] == ["Do you rent out cargo bikes?"]
                seen.append(
                    "Approve saves the answer in the service and the suggestion leaves the list"
                )
                # The approved answer is listed at once, with no reload of the page.
                inside.locator("#answers-count", has_text="1 live").wait_for(timeout=15000)
                rows = answer_rows(inside)
                assert len(rows) == 1, rows
                assert rows[0].startswith("Do you rent out cargo bikes? | Approved "), rows
                assert rows[0].endswith("used in 0 replies in the last 90 days"), rows
                inside.locator("#answers").scroll_into_view_if_needed()
                shot(page, "4-approved")
                seen.append(f"the approved answer is listed at once: {rows}")

                # Another visitor asks; the assistant's sent reply cites the approved answer.
                stack.chatwoot.conversation(30, contact=51)
                stack.visitor_says(30, 3000, "Do you rent out cargo bikes for a weekend?")
                assert stack.chatwoot.public_messages(30) == [CARGO_ANSWER]
                # An answer whose last day has passed is listed, but not as live.
                old = {
                    "title": "Is the workshop open on the winter holiday?",
                    "keywords": ["winter", "holiday"],
                    "answer": "Yes, the workshop opens for the winter holiday.",
                    "expires_on": "2020-01-31",
                }
                assert httpx.post(answers, json=old, headers=session).status_code == 200

                reopen(inside, "overview", "#overview-gaps")
                inside.locator("#overview-gaps div").first.wait_for(timeout=15000)
                figures = figures_of(inside)
                assert figures == ["Gaps found 3", "Closed 1", "Waiting 1", "Used in replies 1"], (
                    figures
                )
                shot(page, "5-overview-after-approve")
                seen.append(f"Overview after a reply cited the approved answer: {figures}")

                reopen(inside, "knowledge", "#answers-list")
                inside.locator("#answers-list .answer").nth(1).wait_for(timeout=15000)
                assert inside.locator("#answers-count").inner_text() == "1 live"
                rows = answer_rows(inside)
                assert len(rows) == 2, rows
                assert rows[0].startswith("Is the workshop open on the winter holiday? | "), rows
                assert "Its last day was 2020-01-31, so it is not used" in rows[0], rows
                assert rows[1].endswith("used in 1 reply in the last 90 days"), rows
                assert (
                    inside.locator("#answers-list .answer")
                    .first.locator(".pill--warn")
                    .inner_text()
                    == "Expired"
                )
                inside.locator("#answers").scroll_into_view_if_needed()
                shot(page, "7-approved-answers-used")
                seen.append(f"each answer shows its use count; expired is not live: {rows}")

                # Remove asks first; Cancel keeps the answer.
                cargo = inside.locator("#answers-list .answer").nth(1)
                cargo.locator('[data-action="remove"]').click()
                assert cargo.locator('[data-action="remove"]').is_hidden()
                assert cargo.locator('[data-action="cancel"]').evaluate(
                    "node => node === document.activeElement"
                )
                assert "The assistant stops using it at once" in cargo.inner_text()
                shot(page, "8-remove-asks-first")
                cargo.locator('[data-action="cancel"]').click()
                assert cargo.locator('[data-action="confirm"]').is_hidden()
                assert cargo.locator('[data-action="remove"]').is_visible()
                assert len(httpx.get(answers, headers=session).json()["answers"]) == 2
                seen.append("Remove asks first, and Cancel keeps the answer")

                # Confirmed, the answer leaves the list and the assistant stops using it.
                cargo.locator('[data-action="remove"]').click()
                cargo.locator('[data-action="confirm"]').click()
                inside.locator("#status.ok").wait_for(timeout=15000)
                assert "no longer uses" in inside.locator("#status").inner_text()
                inside.locator("#answers-list .answer").nth(1).wait_for(
                    state="detached", timeout=15000
                )
                rows = answer_rows(inside)
                assert [row.split(" | ")[0] for row in rows] == [old["title"]], rows
                titles = [a["title"] for a in httpx.get(answers, headers=session).json()["answers"]]
                assert titles == [old["title"]], titles
                stack.chatwoot.conversation(31, contact=52)
                stack.visitor_says(31, 3100, "Do you rent out cargo bikes for a weekend?")
                assert CARGO_ANSWER not in stack.chatwoot.public_messages(31)
                shot(page, "9-removed")
                seen.append("confirmed, Remove takes the answer out; the assistant stops using it")

                # The reply the removed answer already served stays counted on the Overview.
                reopen(inside, "overview", "#overview-gaps")
                inside.locator("#overview-gaps div").first.wait_for(timeout=15000)
                figures = figures_of(inside)
                assert figures[-1] == "Used in replies 1", figures
                seen.append(f"after the removal the Overview still counts its reply: {figures}")
                reopen(inside, "knowledge", "#answers-list")
                inside.locator("#answers-list .answer").first.wait_for(timeout=15000)

                # An answer someone else already removed: the refusal is shown and the list reloads.
                expired_id = httpx.get(answers, headers=session).json()["answers"][0]["id"]
                gone = httpx.post(f"{answers}/{expired_id}/remove", headers=session)
                assert gone.status_code == 200, gone.text
                row = inside.locator("#answers-list .answer").first
                row.locator('[data-action="remove"]').click()
                row.locator('[data-action="confirm"]').click()
                inside.locator("#status.error").wait_for(timeout=15000)
                assert "no such answer" in inside.locator("#status").inner_text()
                inside.locator("#answers-list .answer").first.wait_for(
                    state="detached", timeout=15000
                )
                assert inside.locator("#answers-count").inner_text() == "0 live"
                assert "No answers are approved yet" in inside.locator("#answers-note").inner_text()
                seen.append("removing an answer already removed shows the refusal and reloads")

            except Exception:
                if shots:
                    page.screenshot(path=f"{shots}/failure.png")
                raise
            finally:
                browser.close()

        # An ordinary agent gets the administrators-only message and no suggestion.
        with running(root / "agent") as (stack, origin):
            browser, page, inside = open_console(playwright, origin, OTHER_AGENT_TOKEN)
            try:
                inside.locator("#not-admin").wait_for(state="visible", timeout=15000)
                assert inside.locator("#suggestions-list .suggestion").count() == 0
                assert inside.locator("#answers-list .answer").count() == 0
                shot(page, "6-agent-refused")
                seen.append("an agent who is not an administrator sees no suggestions or answers")
            finally:
                browser.close()
    return seen


def main() -> int:
    for line in check_console(os.environ.get("BROWSER_CONSOLE_SHOTS")):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
