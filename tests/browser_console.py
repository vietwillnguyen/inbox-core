"""A real browser on the real console: suggested answers, the Overview and the quick replies editor.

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

import json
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
                inside.locator("#view-home").wait_for(state="visible", timeout=15000)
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
                inside.locator("#settings-bar").wait_for(state="visible", timeout=15000)
                assert inside.locator("#settings-count").inner_text() == "Nothing changed"
                approve.click()
                inside.locator("#suggestions-count", has_text="1 waiting").wait_for(timeout=15000)
                assert inside.locator("#settings-count").inner_text() == "Nothing changed"
                assert "takes effect at once" in inside.locator("#suggestions").inner_text()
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
                assert rows[0].startswith(
                    "Do you rent out cargo bikes? | Approved from a suggestion, last saved "
                ), rows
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

                reopen(inside, "home", "#overview-gaps")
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
                reopen(inside, "home", "#overview-gaps")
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


QUICK_REPLIES = """
[quick_replies.welcome]
en = "Welcome to the Brambleford Tool Library."

[[quick_replies.buttons]]
id = "hours"
entry = "TL-01"
in_welcome = true
[quick_replies.buttons.words]
en = "Opening hours"
vi = "Giờ mở cửa"

[[quick_replies.buttons]]
id = "where"
entry = "TL-02"
in_welcome = true
[quick_replies.buttons.words]
en = "Where are you"

[[quick_replies.buttons]]
id = "person"
[quick_replies.buttons.words]
en = "Talk to us"
vi = "Gặp nhân viên"
"""


@contextmanager
def running_quick(
    tmp_path: Path,
    golden: bool = True,
    extra: str = "",
    replace: tuple[tuple[str, str], ...] = (),
) -> Iterator[tuple[Stack, str]]:
    """The service with the example library, English and Vietnamese, and two quick replies.

    With ``golden`` (the default) it also holds the example's own 43 sorting tests, as a client
    whose repository supplies a test file would; without it the client has no sorting tests.
    ``replace`` rewrites text of the example file and ``extra`` is appended to the whole file, so a
    journey can start from settings saved before a console change.
    """
    from inbox_core.examples.demo import EXAMPLE_DIR

    port = free_port()
    origin = f"http://127.0.0.1:{port}"
    text = (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
    text = text.replace('es = "Spanish"', 'es = "Spanish"\nvi = "Vietnamese"', 1)
    for old, new in replace:
        assert old in text, old
        text = text.replace(old, new, 1)
    config = tmp_path / "client.toml"
    # A saved choice the page must load: a price setting.
    text = text.replace("[triage]\n", '[triage]\nprices = "published_prices_only"\n', 1)
    config.write_text(text + QUICK_REPLIES + extra, encoding="utf-8")
    stack = build_stack(
        tmp_path,
        history_token=AGENT_TOKEN,
        env={
            "INBOX_CORE_CONFIG": str(config),
            **({"INBOX_CORE_GOLDEN": str(EXAMPLE_DIR / "golden.toml")} if golden else {}),
        },
        chatwoot_origin=CHATWOOT_ORIGIN,
        public_origin=origin,
    )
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


def session_for(origin: str, token: str) -> str:
    """A console session token for the Chatwoot token, as the console signs in."""
    signed = httpx.post(
        f"{origin}/tab/session", json={"chatwoot_token": token}, headers={"Origin": origin}
    )
    return str(signed.json()["session_token"])


def check_quick_reply_editor(shots: str | None = None) -> list[str]:
    """Edit, preview, check, publish and try the quick replies as an administrator."""
    from playwright.sync_api import sync_playwright

    seen: list[str] = []

    def shot(page: Any, name: str) -> None:
        if shots:
            page.screenshot(path=f"{shots}/{name}.png")

    def try_card(inside: Any, name: str) -> None:
        # The console sits in a fixed-height frame; the card's own picture is whole.
        if shots:
            inside.locator("#try").screenshot(path=f"{shots}/{name}.png")

    with sync_playwright() as playwright, tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "admin").mkdir()
        (root / "agent").mkdir()
        with running_quick(root / "admin") as (_stack, origin):
            browser, page, inside = open_console(playwright, origin, ADMIN_TOKEN)
            try:
                inside.locator('[data-view="assistant"]').click()
                outline = inside.locator("[data-outline] > li")
                outline.first.wait_for(timeout=15000)
                rows = [r.get_attribute("data-row") for r in outline.all()]
                assert rows == ["hours", "where", "person"], rows
                person = inside.locator("[data-row=person]")
                assert person.count() == 1
                assert person.inner_text().count("built in") == 1
                assert "Talk to us" in person.inner_text()
                assert inside.locator("[data-row=person] button").count() == 0
                chips = inside.locator("#qr-phone-body [data-menu=chips] button")
                assert [c.inner_text() for c in chips.all()] == [
                    "Opening hours",
                    "Where are you",
                    "Talk to us",
                ]
                shot(page, "q1-outline-and-website-preview")
                seen.append("outline lists both buttons and the built-in Talk to a person")

                # A button's entry and its reply, read-only, with the missing language marked.
                inside.locator("[data-row=hours] .qr-row__title").click()
                editor = inside.locator("[data-editor=hours]")
                assert editor.locator("[data-entry-select]").input_value() == "TL-01"
                reply = editor.locator("[data-reply=en]")
                assert "Wednesdays from 5pm to 8pm" in reply.input_value()
                assert reply.get_attribute("readonly") is not None
                assert editor.locator("[data-missing-reply=vi]").is_visible()
                assert "model answers" in editor.locator("[data-missing-reply=vi]").inner_text()
                missing = editor.locator("[data-missing-words]").inner_text()
                assert "missing in es." in missing, missing
                shot(page, "q2-entry-reply-read-only")
                seen.append("entry reply shown read-only; the language with no reply is marked")
                editor.locator("[data-edit-knowledge]").click()
                inside.locator("#view-knowledge").wait_for(state="visible", timeout=15000)
                inside.locator('[data-view="assistant"]').click()
                seen.append(
                    "Edit in Knowledge opens the Knowledge page; the Assistant page returns"
                )

                # Words: a counter to 20, a refusal past it, then a fixed edit in both languages.
                en = inside.locator("[data-editor=hours] [data-words=en]")
                en.fill("Opening hours for everyone")
                count = inside.locator("[data-editor=hours] .qr-count").first
                assert count.inner_text() == "26/20"
                assert "qr-count--over" in count.get_attribute("class")
                inside.locator("#settings-bar button", has_text="Check").first.click()
                inside.locator("#settings-report").wait_for(timeout=15000)
                assert "A check failed" in inside.locator("#settings-report").inner_text()
                assert "20" in inside.locator("#settings-report").inner_text()
                seen.append("26 characters count as 26/20 and the check refuses the draft")
                en.fill("Opening hours")
                assert count.inner_text() == "13/20"
                inside.locator("[data-editor=hours] [data-words=vi]").fill("Giờ mở cửa nhé")
                # The welcome text is the greeting of the language picked on the Greeting card.
                inside.locator("[data-greeting-language]").select_option("vi")
                inside.locator("[data-welcome-text=vi]").fill("Chào mừng bạn đến thư viện.")

                # Up to 3 next buttons: add three more buttons, so a fourth choice is held back.
                for number in range(3):
                    inside.locator("[data-add-button]").click()
                    inside.locator("[data-editor] [data-words=en]").first.fill(f"More {number}")
                    inside.locator("[data-editor] [data-entry-select]").first.select_option(
                        f"TL-0{number + 3}"
                    )
                inside.locator("[data-row=hours] .qr-row__title").click()
                boxes = inside.locator("[data-editor=hours] [data-next] input[type=checkbox]")
                assert boxes.count() == 4, boxes.count()
                for n in range(3):
                    boxes.nth(n).check()
                assert boxes.nth(3).is_disabled()
                nested = inside.locator("[data-child=where]")
                assert nested.evaluate("e => getComputedStyle(e).marginLeft") == "18px"
                shot(page, "q3-next-buttons-limit")
                seen.append("three next buttons chosen; the fourth is disabled")

                # The preview for each channel, from a welcome menu of six buttons.
                inside.locator('[data-channel="whatsapp"]').click()
                assert inside.locator("#qr-phone-body [data-menu=list]").count() == 1
                assert (
                    inside.locator("#qr-phone-body [data-menu=list]")
                    .inner_text()
                    .startswith("Choose an item")
                )
                shot(page, "q4-whatsapp-list")
                inside.locator('[data-channel="messenger"]').click()
                assert inside.locator("#qr-phone-body [data-menu=chips] button").count() == 6
                inside.locator('[data-channel="instagram"]').click()
                numbered = inside.locator("#qr-phone-body .qr-bubble--bot").last.inner_text()
                assert numbered.splitlines()[0] == "1. Opening hours", numbered
                assert numbered.splitlines()[-1] == "Reply with a number."
                assert len(numbered.splitlines()) == 7
                shot(page, "q5-instagram-numbered")
                inside.locator('[data-channel="web_widget"]').click()
                inside.locator("#qr-language").select_option("vi")
                vi_chips = inside.locator("#qr-phone-body [data-menu=chips] button")
                assert vi_chips.first.inner_text() == "Giờ mở cửa nhé"
                assert vi_chips.last.inner_text() == "Gặp nhân viên"
                assert "Chào mừng" in inside.locator("#qr-phone-body").inner_text()
                inside.locator("#qr-language").select_option("en")
                seen.append(
                    "WhatsApp draws a list past 3 buttons, Messenger and the website chips, "
                    "Instagram numbered lines; Vietnamese words and welcome text in the preview"
                )
                # A button with no reply in the language: the note, and still its next buttons.
                inside.locator("#qr-language").select_option("vi")
                inside.locator("#qr-phone-body [data-menu=chips] [data-button=hours]").click()
                body = inside.locator("#qr-phone-body")
                assert "No Vietnamese reply" in body.inner_text(), body.inner_text()
                assert body.locator("[data-menu=chips] button").count() == 4
                inside.locator("#qr-language").select_option("en")
                inside.locator("#qr-phone-back").click()
                # A tap in the preview shows the entry's reply and the next buttons.
                inside.locator("#qr-phone-body [data-menu=chips] [data-button=hours]").click()
                assert "Wednesdays from 5pm to 8pm" in inside.locator("#qr-phone-body").inner_text()
                assert inside.locator("#qr-phone-body [data-menu=chips] button").count() == 4
                seen.append("a tap in the preview shows the reply and the next buttons")

                # Publish through the version endpoints, then try a greeting in Try a message.
                inside.locator("#settings-bar button", has_text="Check").first.click()
                inside.locator("#settings-report", has_text="The code checks pass").wait_for(
                    timeout=15000
                )
                inside.locator("#settings-bar button.primary").click()
                inside.locator("#status.ok", has_text="Version 2").wait_for(timeout=30000)
                version = httpx.get(
                    f"{origin}/tab/assistant/settings",
                    headers={
                        "Authorization": f"Bearer {session_for(origin, ADMIN_TOKEN)}",
                        "Origin": origin,
                    },
                ).json()
                assert version["version"] == 2
                quick = version["settings"]["quick_replies"]
                assert quick["welcome"]["vi"] == "Chào mừng bạn đến thư viện."
                hours = next(b for b in quick["buttons"] if b["id"] == "hours")
                assert hours["words"] == {"en": "Opening hours", "vi": "Giờ mở cửa nhé"}
                assert hours["next"] == ["where", "button-4", "button-5"]
                seen.append("Publish saved version 2 with the words, entry and next buttons")

                inside.locator('[data-view="test"]').click()
                inside.locator("#try-text").fill("hello")
                inside.locator("#try-button").click()
                inside.locator("#try-result").wait_for(state="visible", timeout=30000)
                inside.locator("#try-result details").evaluate("node => { node.open = true; }")
                steps = inside.locator("#try-steps").inner_text()
                for expected in ("Quick reply", "Menu sent with it", "Opening hours"):
                    assert expected in steps, steps
                assert "Talk to us" in steps
                assert (
                    inside.locator("#try-reply").inner_text()
                    == "Welcome to the Brambleford Tool Library."
                )
                try_card(inside, "q5-try-a-message-menu")
                seen.append("Try a message shows the welcome menu and the buttons")

                # The published Vietnamese words are what version 2 matches.
                inside.locator("#try-text").fill("Giờ mở cửa nhé")
                inside.locator("#try-button").click()
                inside.locator("#try-steps", has_text="TL-01").wait_for(timeout=30000)
                steps = inside.locator("#try-steps").inner_text()
                assert "TL-01" in steps, steps
                assert "Menu sent with it" in steps, steps
                try_card(inside, "q6-try-published-vietnamese-words")
                seen.append("Try a message answers the published Vietnamese words from the entry")
            except Exception:
                if shots:
                    page.screenshot(path=f"{shots}/failure.png")
                raise
            finally:
                browser.close()

        with running_quick(root / "agent") as (_stack, origin):
            browser, page, inside = open_console(playwright, origin, OTHER_AGENT_TOKEN)
            try:
                inside.locator("#not-admin").wait_for(state="visible", timeout=15000)
                assert inside.locator("#dock").is_hidden()
                token = session_for(origin, OTHER_AGENT_TOKEN)
                refused = httpx.get(
                    f"{origin}/tab/assistant/settings",
                    headers={"Authorization": f"Bearer {token}", "Origin": origin},
                )
                assert refused.status_code == 403
                seen.append("a non-administrator sees no console page or bar and is refused")
            finally:
                browser.close()
    return seen


def check_pages(shots: str | None = None) -> list[str]:
    """Walk the seven pages as an administrator: one draft across pages, one bar, names before ids.

    Intent (INC-195, part console-pages): the six tabs and the 14 Settings sections become seven
    pages; a draft edited on two pages publishes as one version and History restores it; a card
    that acts at once says so and never counts in the bar; inboxes, topics and sources are read by
    name with the id or code name small beside them.
    """
    from playwright.sync_api import sync_playwright

    seen: list[str] = []

    def shot(page: Any, name: str) -> None:
        if shots:
            page.screenshot(path=f"{shots}/{name}.png", full_page=True)

    with sync_playwright() as playwright, tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "admin").mkdir()
        with running_quick(root / "admin") as (_stack, origin):
            browser, page, inside = open_console(playwright, origin, ADMIN_TOKEN)
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            # The stand-in gives only "Inbox 1"; Chatwoot would name it.
            def rename(route: Any) -> None:
                response = route.fetch()
                text = response.text().replace('"Inbox 1"', '"Brambleford front desk"')
                route.fulfill(response=response, body=text)

            page.route("**/tab/assistant/overview", rename)
            try:
                inside.locator("#view-home").wait_for(state="visible", timeout=15000)

                # A failed settings read leaves the at-once pages drawn and says why.
                def refuse(route: Any) -> None:
                    route.fulfill(
                        status=500,
                        content_type="application/json",
                        body='{"error": "The settings are down."}',
                    )

                page.route("**/tab/assistant/settings", refuse)
                page.reload()
                inside.locator("#status.error", has_text="The settings are down.").wait_for(
                    timeout=15000
                )
                inside.locator("#view-home .card").first.wait_for(state="visible", timeout=15000)
                page.unroute("**/tab/assistant/settings")
                page.reload()
                inside.locator("#view-home").wait_for(state="visible", timeout=15000)
                seen.append("a failed settings read keeps Home drawn and its reason on screen")
                tabs = [t.strip() for t in inside.locator(".tab-button:visible").all_inner_texts()]
                assert tabs == [
                    "Home",
                    "Knowledge",
                    "Assistant",
                    "Who answers",
                    "Channels",
                    "Test",
                    "Models",
                ], tabs
                for gone in ("responses", "identity", "settings", "overview"):
                    assert inside.locator(f'[data-view="{gone}"]').count() == 0, gone
                seen.append(
                    f"seven tabs, and Responses, Identity and Settings are not among them: {tabs}"
                )
                inside.locator("#settings-bar").wait_for(state="visible", timeout=15000)
                assert inside.locator("#settings-count").inner_text() == "Nothing changed"
                shot(page, "p1-home")

                # Every form the table assigns is on its page, found by its card's heading.
                homes = {
                    "home": ["Last 7 days"],
                    "knowledge": [
                        "About your organisation",
                        "Sources",
                        "Ask for a source",
                        "Advanced",
                    ],
                    "assistant": [
                        "Profile",
                        "Greeting and sign-off",
                        "Languages",
                        "Tone",
                        "Limits",
                        "Quick replies",
                    ],
                    "who": ["What goes to a person"],
                    "channels": ["Where the assistant answers", "Who is told"],
                    "test": ["Try a message", "Your tests"],
                    "models": ["Routes, first tried first", "Spend", "Replace a key"],
                }
                for view, headings in homes.items():
                    inside.locator(f'[data-view="{view}"]').click()
                    inside.locator(f"#view-{view} h2", has_text=headings[-1]).first.wait_for(
                        state="visible", timeout=15000
                    )
                    found = inside.locator(f"#view-{view} h2").all_inner_texts()
                    for heading in headings:
                        assert heading in found, (view, heading, found)
                seen.append("every form the table names is on its page, found by its card heading")
                inside.locator('[data-view="knowledge"]').click()
                inside.get_by_role("button", name="Add a source").click()
                source = inside.locator("#view-knowledge [data-slot=sources] li.category").first
                source.wait_for(state="visible", timeout=15000)
                source.get_by_label("Address").fill("https://example.org/library")
                # The title is drawn from the draft, so it follows the address on the next visit.
                inside.locator('[data-view="home"]').click()
                inside.locator('[data-view="knowledge"]').click()
                source = inside.locator("#view-knowledge [data-slot=sources] li.category").first
                source.wait_for(state="visible", timeout=15000)
                title = source.locator("b").first.inner_text()
                assert title == "Website \u00b7 https://example.org/library", title
                assert source.locator(".code-name").first.inner_text(), title
                seen.append(f"a source reads by kind and address with its id small: {title}")
                shot(page, "p2b-sources")
                source.get_by_role("button", name="Remove source").click()
                inside.locator('[data-view="home"]').click()

                # One draft across pages: two pages edited, one bar counting them.
                inside.locator('[data-view="knowledge"]').click()
                inside.locator("#view-knowledge .card--draft").first.wait_for(timeout=15000)
                heading = inside.locator("#view-knowledge .card--draft h2").first.inner_text()
                assert heading == "About your organisation", heading
                inside.locator("#view-knowledge .card--draft input").first.fill(
                    "Brambleford Tool Library and Workshop"
                )
                shot(page, "p2-knowledge")
                inside.locator('[data-view="assistant"]').click()
                inside.locator("#view-assistant [data-slot=tone] textarea").first.wait_for(
                    timeout=15000
                )
                inside.locator("#view-assistant [data-slot=tone] textarea").first.fill(
                    "Friendly and plain, short sentences."
                )
                shot(page, "p3-assistant")
                inside.locator('[data-view="channels"]').click()
                inside.locator("#view-channels table[data-list=loaded]").wait_for(timeout=15000)
                row = inside.locator("#view-channels tr[data-inbox='1']")
                row.wait_for(timeout=15000)
                assert "Brambleford front desk" in row.inner_text(), row.inner_text()
                assert row.locator(".code-name").inner_text() == "Inbox 1"
                # No step broker here, so whether the bot is attached is not shown; this stack's
                # host keeps every inbox on a mode, which the row says in words and cannot change.
                assert "Not shown" in row.inner_text(), row.inner_text()
                assert "The host keeps every inbox on" in row.inner_text(), row.inner_text()
                assert row.locator("select, input").count() == 0
                shot(page, "p4-channels")
                told = inside.locator("#view-channels h2", has_text="Who is told")
                card = told.locator(
                    "xpath=ancestor::*[self::section or contains(@class,'card')][1]"
                )
                said = card.inner_text()
                # INC-216: Chatwoot tells an agent on assignment, and a team only through an
                # online member, so the card must not promise the team is told.
                assert "A team on a row is told only when" in said, said
                assert "with nobody online, nobody is told" in said, said
                assert "Also tell a place outside Chatwoot" in said, said
                if shots:
                    card.screenshot(path=f"{shots}/who-is-told.png")
                seen.append("the Who is told card says an offline team is not told")
                inside.locator('[data-view="who"]').click()
                inside.locator("#view-who tr.topic-row").first.wait_for(timeout=15000)
                topic = inside.locator("#view-who tr.topic-row").first
                assert topic.locator("b").inner_text() == "Faq", topic.inner_text()
                assert topic.locator(".code-name").inner_text() == "faq"
                shot(page, "p5-who-answers")
                inside.locator("#view-who tr.catch-all-row").scroll_into_view_if_needed()
                shot(page, "p5b-who-anything-else")
                # Put the unsure row at the top, so it sits whole below the bar under the page.
                inside.locator("#view-who tr.rule-row").nth(0).evaluate(
                    "(row) => row.scrollIntoView({ block: 'start' })"
                )
                shot(page, "p5c-who-unsure")
                # One table: no card, field or select outside it.
                outside = inside.locator(
                    "#view-who [data-slot=topics] :is(input, select, textarea, button):not(table *)"
                ).count()
                assert outside == 0, outside
                titles = inside.locator("#view-who tr.rule-row b").all_inner_texts()
                assert titles == [
                    "Your knowledge has no answer, or the assistant is unsure",
                    "The visitor asks for a person, or says the answer did not help",
                    "Refunds, discounts, disputes and any other money matter",
                    "What something costs",
                ], titles
                # The list ends in Anything else, the catch-all, and holds no choice that drafts.
                last = inside.locator("#view-who tbody tr").last
                assert "Anything else" in last.inner_text(), last.inner_text()
                assert inside.locator("#view-who .heading-row").count() == 0
                note = inside.locator("#view-who .note-row").inner_text()
                assert "A channel set to Draft holds every reply" in note
                assert "Nobody" in note, note
                assert "Must not be missed" in note, note
                assert "Goes to is read from Chatwoot" in note, note
                heads = inside.locator("#view-who thead th").all_inner_texts()
                assert heads == ["When", "Who answers", "Goes to", "Test cases"], heads
                for select in inside.locator("#view-who select").all():
                    offered = select.locator("option").all_inner_texts()
                    assert not any("draft" in text.lower() for text in offered), offered

                def who_of(name: str) -> str:
                    return str(
                        inside.locator(
                            f'#view-who select[aria-label="Who answers {name}"]'
                        ).input_value()
                    )

                # The tool library example as saved. A retired approval list loads as a person in
                # tests/test_config.py and tests/chatwoot/test_live_settings.py; here it would
                # also break the 43 saved sorting tests, which expect those topics answered.
                loaded = {
                    name: who_of(name)
                    for name in (
                        "Faq",
                        "Membership",
                        "Reservation",
                        "Damage report",
                        "Automated",
                        "Anything else",
                    )
                }
                assert loaded == {
                    "Faq": "assistant",
                    "Membership": "assistant",
                    "Reservation": "person",
                    "Damage report": "person",
                    "Automated": "nobody",
                    "Anything else": "person",
                }, loaded
                catch_all_options = inside.locator(
                    '#view-who select[aria-label="Who answers Anything else"] option'
                ).evaluate_all("(options) => options.map((option) => option.value)")
                assert catch_all_options == ["assistant", "person"], catch_all_options
                rules = inside.locator("#view-who tr.rule-row")
                assert rules.nth(3).locator("select").input_value() == "published_prices_only"
                prices_offered = (
                    rules.nth(3)
                    .locator("select option")
                    .evaluate_all("(options) => options.map((option) => option.value)")
                )
                assert prices_offered == ["published_prices_only", "always_hand_off"], (
                    prices_offered
                )
                assert rules.nth(3).locator("textarea").input_value() == ""
                assert rules.nth(0).locator('input[type="number"]').input_value() == "60"
                # Counts stated from the example's own set: 14 faq cases, 3 that mention
                # money, 2 that ask for a person.
                row = inside.locator("#view-who tr.topic-row").first
                assert row.locator("button[data-go=test]").inner_text() == "14"
                counts = [
                    rules.nth(i).locator("button[data-go=test]").inner_text() for i in (1, 2, 3)
                ]
                assert counts == ["2", "3", "0"], counts
                assert rules.nth(0).locator("td").nth(3).inner_text() == "No test flag"

                def draft_rule(name: str) -> str:
                    return str(
                        inside.locator("body").evaluate(
                            """(_, name) => JSON.stringify(
                          window.InboxDraft.categories().find((c) => c.name === name))""",
                            name,
                        )
                    )

                def live_rule(name: str) -> str:
                    return str(
                        inside.locator("body").evaluate(
                            """(_, name) => JSON.stringify(
                          window.InboxDraft.get(["triage", "categories"],
                            window.InboxDraft.S.live.settings).find((c) => c.name === name))""",
                            name,
                        )
                    )

                def retired_keys() -> list[object]:
                    return list(
                        inside.locator("body").evaluate(
                            """(_) => [
                              window.InboxDraft.get(["delivery", "approval_categories"]),
                              window.InboxDraft.get(["delivery", "auto_languages"]),
                            ].filter((value) => value !== undefined)"""
                        )
                    )

                assert retired_keys() == [], retired_keys()
                # Each choice writes the settings it always wrote, and putting it back restores
                # the saved topic exactly, including a topic saved with no escalates_to.
                # What each pick leaves in escalates_to: reservation is saved without one.
                tier: dict[str, dict[str, str | None]] = {
                    "faq": {
                        "nobody": "skip",
                        "assistant": "needs_admin",
                        "person": "needs_admin",
                    },
                    "reservation": {
                        "nobody": "skip",
                        "assistant": "needs_admin",
                        "person": None,
                    },
                }
                for name, key in (("Faq", "faq"), ("Reservation", "reservation")):
                    saved = loaded[name]
                    for pick in ("nobody", "assistant", "person"):
                        inside.locator(
                            f'#view-who select[aria-label="Who answers {name}"]'
                        ).select_option(pick)
                        rule = json.loads(draft_rule(key))
                        assert who_of(name) == pick
                        assert rule.get("auto_answer", False) == (pick == "assistant")
                        assert rule.get("escalates_to") == tier[key][pick], (key, pick, rule)
                    inside.locator(
                        f'#view-who select[aria-label="Who answers {name}"]'
                    ).select_option(saved)
                    assert draft_rule(key) == live_rule(key), (key, draft_rule(key))
                    assert retired_keys() == [], retired_keys()

                # "Must not be missed" is the topic's level, ticked in its Edit form; the list
                # reads "A person" for it.
                def tick(name: str) -> Any:
                    row = inside.locator("#view-who tr.topic-row", has_text=name)
                    if row.locator("details.fold").first.get_attribute("open") is None:
                        row.locator("details.fold > summary").first.click()
                    return row.locator("input[type=checkbox]")

                assert tick("Damage report").is_checked()
                assert not tick("Faq").is_checked()
                tick("Damage report").uncheck()
                assert json.loads(draft_rule("damage_report"))["escalates_to"] == "needs_admin"
                assert who_of("Damage report") == "person"
                tick("Damage report").check()
                assert draft_rule("damage_report") == live_rule("damage_report")
                tick("Faq").check()
                ticked = json.loads(draft_rule("faq"))
                assert ticked.get("auto_answer", False) is False, ticked
                assert ticked["escalates_to"] == "needs_executive", ticked
                assert who_of("Faq") == "person"
                tick("Faq").uncheck()
                assert json.loads(draft_rule("faq"))["escalates_to"] == "needs_admin"
                # A select left on its value fires no change, so go away and come back.
                faq_choice = inside.locator('#view-who select[aria-label="Who answers Faq"]')
                faq_choice.select_option("nobody")
                faq_choice.select_option("assistant")
                assert draft_rule("faq") == live_rule("faq")
                # The catch-all can be handed to the assistant and back.
                anything = inside.locator(
                    '#view-who select[aria-label="Who answers Anything else"]'
                )
                anything.select_option("assistant")
                assert json.loads(draft_rule("other")).get("auto_answer") is True
                anything.select_option("person")
                assert draft_rule("other") == live_rule("other")
                # With no step broker behind this console, Goes to says so in words.
                goes = (
                    inside.locator("#view-who tr.topic-row", has_text="Reservation")
                    .locator("td")
                    .nth(2)
                )
                assert "no step broker" in goes.inner_text(), goes.inner_text()
                percent = rules.nth(0).locator('input[type="number"]')
                percent.fill("65")
                saved_threshold = inside.locator("body").evaluate(
                    "(_) => window.InboxDraft.get(['triage', 'confidence_threshold'])"
                )
                assert saved_threshold == 0.65, saved_threshold
                percent.fill("0.6")
                percent.blur()
                assert percent.input_value() == "65", percent.input_value()
                kept = inside.locator("body").evaluate(
                    "(_) => window.InboxDraft.get(['triage', 'confidence_threshold'])"
                )
                assert kept == 0.65, kept
                percent.fill("60")
                price = rules.nth(3).locator("select")
                price.select_option("always_hand_off")
                assert (
                    inside.locator("body").evaluate(
                        "(_) => window.InboxDraft.get(['triage', 'prices'])"
                    )
                    == "always_hand_off"
                )
                price.select_option("published_prices_only")
                rules.nth(3).locator("textarea").fill("opening hours")
                assert inside.locator("body").evaluate(
                    "(_) => window.InboxDraft.get(['triage', 'published_money_topics'])"
                ) == ["opening hours"]
                rules.nth(3).locator("textarea").fill("")
                row.locator("button[data-go=test]").click()
                inside.locator("#view-test").wait_for(state="visible", timeout=15000)
                seen.append(
                    "Who answers is one short list ending in Anything else; no choice drafts"
                )
                inside.locator('[data-view="who"]').click()
                inside.locator('[data-view="test"]').click()
                inside.locator("#view-test #tests-add").wait_for(timeout=15000)
                shot(page, "p6-test")
                inside.locator('[data-view="models"]').click()
                inside.locator("#models-note").wait_for(state="attached", timeout=15000)
                inside.locator("#models-key-card, #models-routes").first.wait_for(state="attached")
                shot(page, "p7-models")
                count = inside.locator("#settings-count").inner_text()
                assert count.startswith("Unpublished changes on Knowledge, Assistant."), count
                dots = [
                    b.get_attribute("data-view")
                    for b in inside.locator(".tab-button:has(.dot)").all()
                ]
                assert dots == ["knowledge", "assistant"], dots
                seen.append(f"edits on two pages are one draft, counted once in the bar: {count}")

                # Pressing an at-once control leaving the bar alone is checked in check_console.
                notes = inside.locator("#view-models .card--now .now-note")
                notes.first.wait_for(state="visible", timeout=15000)
                notes = notes.all_inner_texts()
                assert len(notes) == 2, notes
                assert all("Takes effect at once" in n for n in notes), notes
                seen.append(
                    "Models' route and key cards say in words that they take effect at once"
                )

                # Check and Publish from a page that holds none of the edits: one version.
                inside.locator("#settings-bar button", has_text="Check").first.click()
                inside.locator("#settings-report", has_text="The code checks pass").wait_for(
                    timeout=15000
                )
                inside.locator("#settings-bar button.primary").click()
                inside.locator("#status.ok", has_text="Version 2").wait_for(timeout=30000)
                token = session_for(origin, ADMIN_TOKEN)
                head = {"Authorization": f"Bearer {token}", "Origin": origin}
                live = httpx.get(f"{origin}/tab/assistant/settings", headers=head).json()
                assert live["version"] == 2
                assert (
                    live["settings"]["organisation"]["name"]
                    == "Brambleford Tool Library and Workshop"
                )
                assert (
                    live["settings"]["voice"]["languages"]["en"]["tone"]
                    == "Friendly and plain, short sentences."
                )
                assert inside.locator("#settings-count").inner_text() == "Nothing changed"
                assert inside.locator(".tab-button .dot").count() == 0
                seen.append(
                    "one Publish saved both pages' edits as version 2; the bar and the dots cleared"
                )

                # History is in the same bar on every page; Restore publishes version 1 again as 3.
                inside.locator("#settings-bar button", has_text="History").click()
                inside.locator("#settings-history", has_text="Version 2, running").wait_for(
                    timeout=15000
                )
                shot(page, "p8-history")
                inside.locator('button[aria-label="Restore version 1"]').click()
                inside.locator("#settings-history button.primary").click()
                inside.locator("#status.ok", has_text="Version 3").wait_for(timeout=30000)
                live = httpx.get(f"{origin}/tab/assistant/settings", headers=head).json()
                assert live["settings"]["organisation"]["name"] == "Brambleford Tool Library"
                seen.append(
                    "History restores version 1 from a page of another edit; it runs as version 3"
                )
                assert errors == [], errors
            except Exception:
                if shots:
                    page.screenshot(path=f"{shots}/failure.png")
                raise
            finally:
                browser.close()
    return seen


LEGACY = """
[voice]
tone = "Plain and kind"
sign_off = "Thanks, the library team"

[history]
turns = 0
"""


def check_assistant_page(shots: str | None = None) -> list[str]:
    """Edit the Assistant page as an administrator, starting from settings saved before it changed.

    Intent (INC-195, part assistant-page): the greeting, sign-off and hand-off line sit beside a
    chat preview that follows the typing; languages are picked by name with the console filling
    the code; tone is per language; the limits say what they count and hold the earlier messages
    the assistant reads and a time zone picked from a list; the line that says it is an AI stays
    optional under More messages; settings saved before load unchanged and no setting key changes.
    """
    from playwright.sync_api import sync_playwright

    seen: list[str] = []

    def shot(page: Any, name: str) -> None:
        if shots:
            page.screenshot(path=f"{shots}/{name}.png", full_page=True)

    legacy_zone = (
        ('timezone = "Europe/London"', 'timezone = "Etc/GMT+5"'),
        ('vi = "Vietnamese"', 'vi = "Vietnamese"\npt-br = "Portuguese (Brazil)"'),
    )
    with sync_playwright() as playwright, tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "admin").mkdir()
        with running_quick(root / "admin", extra=LEGACY, replace=legacy_zone) as (_stack, origin):
            browser, page, inside = open_console(playwright, origin, ADMIN_TOKEN)
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                token = session_for(origin, ADMIN_TOKEN)
                head = {"Authorization": f"Bearer {token}", "Origin": origin}
                before = httpx.get(f"{origin}/tab/assistant/settings", headers=head).json()
                inside.locator('[data-view="assistant"]').click()
                inside.locator("#view-assistant [data-slot=limits] select").wait_for(timeout=15000)
                assert inside.locator("#settings-count").inner_text() == "Nothing changed"
                seen.append(
                    "opening Assistant on settings saved before changes nothing in the draft"
                )

                # Settings saved before show as they were: a sign-off at the top of the voice, a
                # language whose code is not two letters, a time zone no list offers.
                greeting = inside.locator("#view-assistant [data-slot=greeting]")
                sign_off = greeting.get_by_label("Sign-off", exact=True)
                assert sign_off.input_value() == "Thanks, the library team"
                assert (
                    inside.locator("[data-language=pt-br]")
                    .inner_text()
                    .startswith("Portuguese (Brazil)")
                )
                assert inside.locator("[data-language=pt-br] .code-name").inner_text() == "pt-br"
                zone = inside.locator("#view-assistant [data-slot=limits]").get_by_label(
                    "Time zone"
                )
                assert zone.input_value() == "Etc/GMT+5"
                shared_tone = inside.locator("#view-assistant [data-slot=tone] details.fold")
                assert shared_tone.locator("summary").inner_text() == "All languages"
                shared_tone.locator("summary").click()
                assert shared_tone.locator("textarea").input_value() == "Plain and kind"
                seen.append(
                    "a top-level sign-off and tone, code pt-br and zone Etc/GMT+5 load as saved"
                )

                # A live preview: typing changes the chat before anything is published, and the
                # field keeps its focus.
                preview = inside.locator("#greeting-preview-body")
                text = greeting.locator("[data-welcome-text=en]")
                text.fill("")
                text.press_sequentially("Hello from the tool library.")
                assert "Hello from the tool library." in preview.inner_text()
                focused = text.evaluate("node => node === document.activeElement")
                assert focused
                assert "Thanks, the library team" in preview.inner_text()
                sign_off.fill("Happy borrowing")
                assert "Happy borrowing" in preview.inner_text()
                assert "Thanks, the library team" not in preview.inner_text()
                hand_off = greeting.get_by_label("Hand-off line", exact=True)
                hand_off.fill("A volunteer will answer soon.")
                assert "A volunteer will answer soon." in preview.inner_text()
                assert inside.locator("#settings-count").inner_text() != "Nothing changed"
                shot(page, "a1-greeting-preview")
                seen.append(
                    "greeting, sign-off and hand-off line show in the chat as they are typed"
                )

                # Another language shows its own words, falling back to the default's.
                greeting.locator("[data-greeting-language]").select_option("es")
                assert "Gracias por escribir" in preview.inner_text()
                assert "Hello from the tool library." in preview.inner_text()
                greeting.locator("[data-greeting-language]").select_option("en")
                seen.append("Spanish shows its own hand-off line and the default's greeting")

                # More messages: folded, the AI line optional with its one sentence.
                more = greeting.locator("details.fold")
                assert more.get_attribute("open") is None
                more.locator("summary").click()
                legend = more.locator("legend", has_text="Line that says it is an AI")
                assert legend.count() == 1
                said = more.inner_text()
                assert "Goes before the first reply" in said
                assert "some channels and laws ask for one" in said
                assert "Empty sends no line" in said
                assert "fixed replies by topic" in said.lower()
                shot(page, "a2-more-messages")
                seen.append("More messages holds the optional AI line with its sentence")

                # Languages by name: the code is filled in, a language added once.
                languages = inside.locator("#view-assistant [data-slot=languages]")
                offered = languages.locator("select[name=language] option").all_inner_texts()
                assert "French" in offered, offered
                assert "English" not in offered, offered
                languages.locator("select[name=language]").select_option(label="French")
                languages.get_by_role("button", name="Add a language").click()
                row = inside.locator("[data-language=fr]")
                row.wait_for(timeout=15000)
                assert row.locator(".code-name").inner_text() == "fr"
                # A new language answers by default; handing it to a person narrows.
                assert row.locator("select").input_value() == "own"
                row.locator("select").select_option(label="A person answers")
                row.locator("select").select_option(label="The assistant answers")
                # Narrowing keeps the publish free of the golden-set test.
                inside.locator("[data-language=en] select").select_option(label="A person answers")
                # A second mode change must not undo the first: the draft is read at each change.
                row.locator("select").select_option(label="A person answers")
                inside.locator("[data-language=en] select").select_option(label="A person answers")
                inside.locator('[data-view="home"]').click()
                inside.locator('[data-view="assistant"]').click()
                assert inside.locator("[data-language=fr] select").input_value() == "person"
                assert inside.locator("[data-language=en] select").input_value() == "person"
                row = inside.locator("[data-language=fr]")
                row.locator("select").select_option(label="A person answers")
                assert inside.locator("[data-language=en] .pill").inner_text() == "Default"
                assert inside.locator("[data-language] .pill").count() == 1
                shot(page, "a3-languages")
                seen.append("French is picked by name, saved as fr; each language has an answerer")

                # Removing a language removes every setting keyed by it, button words included.
                inside.locator('button[aria-label="Remove language Vietnamese"]').click()
                inside.locator("[data-language=vi]").wait_for(state="detached")
                inside.locator('button[aria-label="Remove language Portuguese (Brazil)"]').click()
                inside.locator("[data-language=pt-br]").wait_for(state="detached")

                # Tone per language; the new language has its own block.
                block = inside.locator("[data-tone-language=fr]")
                block.get_by_label("Tone, in your own words").fill("Chaleureux et simple.")
                block.get_by_label("Formality").select_option("formal")

                # Limits: each labelled by what the code counts, with the earlier messages beside.
                limits = inside.locator("#view-assistant [data-slot=limits]")
                said = limits.inner_text()
                assert "stops for loops and abuse" in said
                one = limits.get_by_label("Replies in one conversation, at most")
                assert one.input_value() == "3"
                limits.get_by_label("Replies a day, at most", exact=True).fill("25")
                limits.get_by_label("Conversations a day with one person, at most").fill("1")
                turns = limits.get_by_label(
                    "Earlier messages of a conversation the assistant reads"
                )
                turns.fill("3")
                # Reading earlier messages needs an agent's token, kept beside the limits.
                limits.locator("details.fold summary").click()
                assert limits.get_by_label("History reader's token").is_visible()
                assert "AI model provider" in limits.inner_text()
                assert "privacy wording must say so first" in limits.inner_text()
                zone.select_option("America/New_York")
                shot(page, "a4-limits")
                seen.append(
                    "limits are labelled by what they count; earlier messages sit with them"
                )

                # Check and publish; the settings keep their names and hold what was typed.
                inside.locator("#settings-bar button", has_text="Check").first.click()
                inside.locator("#settings-report").wait_for(timeout=15000)
                report = inside.locator("#settings-report")
                inside.locator("#settings-report", has_text="checks").wait_for(timeout=15000)
                assert "The code checks pass" in report.inner_text(), report.inner_text()
                inside.locator("#settings-bar button.primary").click()
                inside.locator("#status.ok", has_text="Version 2").wait_for(timeout=30000)
                live = httpx.get(f"{origin}/tab/assistant/settings", headers=head).json()
                settings = live["settings"]
                assert settings["quick_replies"]["welcome"]["en"] == "Hello from the tool library."
                assert settings["voice"]["sign_off"] == "Happy borrowing"
                assert settings["delivery"]["holding"]["en"] == "A volunteer will answer soon."
                assert settings["triage"]["languages"]["fr"] == "French"
                assert "pt-br" not in settings["triage"]["languages"]
                assert "vi" not in settings["triage"]["languages"]
                for button in settings["quick_replies"]["buttons"]:
                    assert "vi" not in button.get("words", {}), button
                assert settings["voice"]["tone"] == "Plain and kind"
                assert settings["triage"]["person_languages"] == ["en", "fr"], settings["triage"]
                assert settings["voice"]["languages"]["fr"] == {
                    "tone": "Chaleureux et simple.",
                    "formality": "formal",
                }
                assert settings["delivery"]["daily_send_cap"] == 25
                assert settings["delivery"]["per_sender_daily_cap"] == 1
                assert settings["history"]["turns"] == 3
                assert settings["delivery"]["timezone"] == "America/New_York"
                assert "disclosure" not in settings["delivery"], settings["delivery"]
                # Nothing but what was typed changed: the keys the page owns are the keys of before.
                for name in ("agent", "templates", "organisation", "knowledge"):
                    assert settings.get(name) == before["settings"].get(name), name
                seen.append("one publish saved every edit under the settings' existing names")
                assert errors == [], errors
            except Exception:
                if shots:
                    page.screenshot(path=f"{shots}/failure.png")
                raise
            finally:
                browser.close()
    return seen


KNOWLEDGE_SOURCES = """

[knowledge]

[[knowledge.sources]]
id = "site"
type = "website"
url = "https://www.example.org"
include = ["/careers/*", "/docs/*/intro"]
exclude = ["/staff/*"]

[[knowledge.sources]]
id = "answers"
type = "markdown"
path = "knowledge/answers.md"

[[knowledge.sources]]
id = "posts"
type = "instagram"
account_id = "17841400000000000"
model = "openrouter/example-model"
"""

SYNCED_SITE = """<!-- Generated by `python -m inbox_core.knowledge sync` -->
## site-1111111111 Home
Welcome.

## site-2222222222 Visit
Come in.
"""


@contextmanager
def running_knowledge(
    tmp_path: Path, status: dict[str, Any] | None = None, **stack_options: Any
) -> Iterator[tuple[Stack, str]]:
    """The service with a website, an answers file and an Instagram source.

    It has no sync result unless ``status`` is given.
    """
    from inbox_core.examples.demo import EXAMPLE_DIR

    port = free_port()
    origin = f"http://127.0.0.1:{port}"
    config = tmp_path / "client.toml"
    config.write_text(
        (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8") + KNOWLEDGE_SOURCES,
        encoding="utf-8",
    )
    knowledge = tmp_path / "knowledge.md"
    knowledge.write_text(SYNCED_SITE, encoding="utf-8")
    if status is not None:
        (tmp_path / "status.json").write_text(json.dumps(status), encoding="utf-8")
    stack = build_stack(
        tmp_path,
        env={
            "INBOX_CORE_CONFIG": str(config),
            "INBOX_CORE_KNOWLEDGE": str(knowledge),
            "INBOX_CORE_KNOWLEDGE_STATUS": str(tmp_path / "status.json"),
        },
        chatwoot_origin=CHATWOOT_ORIGIN,
        public_origin=origin,
        **stack_options,
    )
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


def check_knowledge_page(shots: str | None = None) -> list[str]:
    """The Knowledge page's one list of sources, its editor and its Suggested answers card.

    Intent (INC-195): each source is one sentence with no dash; a website asks for its address
    and every page or only some parts, with plain address starts and today's patterns kept under
    Advanced; the answers file says where it is kept; Suggested answers always says On or Off,
    and why and who when off; reading earlier messages is on the Assistant page.
    """
    from playwright.sync_api import sync_playwright

    seen: list[str] = []

    def shot(page: Any, name: str) -> None:
        if shots:
            page.screenshot(path=f"{shots}/{name}.png", full_page=True)

    with (
        sync_playwright() as playwright,
        tempfile.TemporaryDirectory() as folder,
        running_knowledge(Path(folder)) as (_stack, origin),
    ):
        browser, page, inside = open_console(playwright, origin, ADMIN_TOKEN)
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            inside.locator('[data-view="knowledge"]').wait_for(timeout=15000)
            inside.locator('[data-view="knowledge"]').click()
            rows = inside.locator("#view-knowledge [data-slot=sources] li.category")
            rows.first.wait_for(timeout=15000)
            inside.locator("#view-knowledge .source-says", has_text="Live").wait_for(timeout=15000)
            says = inside.locator("#view-knowledge .source-says").all_inner_texts()
            assert says == ["Live, 2 entries.", "Not read yet.", "Not read yet."], says
            everything = inside.locator("#view-knowledge [data-slot=sources]").inner_text()
            assert not re.search(r"(^|\s)[-\u2013\u2014](\s|$)", everything), everything
            seen.append(f"each source is one sentence and no row shows a dash: {says}")

            answers_row = rows.nth(1).inner_text()
            assert "knowledge/answers.md" in answers_row, answers_row
            assert "beside your organisation's settings file" in answers_row, answers_row
            assert "changes by a commit there" in answers_row, answers_row
            seen.append("the answers file's row says where it is kept and that a commit changes it")

            state = inside.locator("#suggestions-state").inner_text()
            note = inside.locator("#suggestions-note").inner_text()
            assert state == "Off", state
            assert "Turn it on in the card above" in note, note
            seen.append(f"Suggested answers reads Off and says where to turn it on: {note[:60]}")

            # Opening the editor shows the saved patterns as plain starts, and changes nothing.
            rows.first.get_by_role("button", name="Edit source").click()
            only = rows.first.get_by_label("Only some parts")
            assert only.is_checked()
            read = rows.first.get_by_label("Read only pages whose address starts with")
            skip = rows.first.get_by_label("Skip pages whose address starts with")
            assert read.input_value() == "/careers/", read.input_value()
            assert skip.input_value() == "/staff/", skip.input_value()
            rows.first.get_by_text("Advanced").first.click()
            other = rows.first.get_by_label("Other patterns to read")
            assert other.input_value() == "/docs/*/intro", other.input_value()
            assert inside.locator("#settings-count").inner_text() == "Nothing changed"
            shot(page, "k1-website-editor")
            seen.append("saved patterns load as plain starts and Advanced, with nothing changed")

            read.fill("/careers/\nabout/")
            skip.fill("")
            held = inside.locator("body").evaluate(
                "() => window.InboxDraft.S.draft.knowledge.sources[0].include"
            )
            assert held == ["/careers/*", "/about/*", "/docs/*/intro"], held
            read.fill("https://www.example.org/careers/\nhttps://other.example.net/x/")
            held = inside.locator("body").evaluate(
                "() => window.InboxDraft.S.draft.knowledge.sources[0].include"
            )
            assert held == ["/careers/*", "/docs/*/intro"], held
            seen.append("typed starts save as patterns, a pasted link keeps its path, others stay")
            every = rows.first.get_by_label("Every page on this site")
            every.check()
            assert rows.first.get_by_label("Read only pages whose address starts with").count() == 0
            assert inside.locator("#settings-count").inner_text() != "Nothing changed"
            seen.append("Every page on this site removes the parts it read and skipped")

            # A source added here keeps the warning: saved, but not read by the sync yet.
            inside.get_by_role("button", name="Add a source").click()
            added = rows.nth(3)
            added.get_by_label("Address").fill("https://example.org/library")
            text = added.inner_text()
            assert "nightly sync does not read it until your organisation's file has it too" in text
            assert "Not read yet." in text, text
            shot(page, "k2-added-source")
            seen.append("a source added here says the sync does not read it until the file has it")

            # Instagram keeps its model field.
            rows.nth(2).get_by_role("button", name="Edit source").click()
            shown = rows.nth(2).inner_text()
            assert "Model: openrouter/example-model" in shown, shown
            assert rows.nth(2).get_by_label("Model").count() == 0
            seen.append("the Instagram source shows its model and links to Models")

            # Reading earlier messages is on the Assistant page, not on Knowledge.
            assert (
                inside.locator("#view-knowledge", has_text="Reading earlier messages").count() == 0
            )
            inside.locator('[data-view="assistant"]').click()
            inside.locator("#view-assistant summary", has_text="Reading earlier messages").wait_for(
                timeout=15000
            )
            seen.append("Reading earlier messages sits on the Assistant page, under Limits")
            assert errors == [], errors
        except Exception:
            if shots:
                page.screenshot(path=f"{shots}/failure.png")
            raise
        finally:
            browser.close()
    # With sync results kept, a row says Synced and the viewer's own date, never the placeholder.
    kept = {
        "version": 1,
        "at": "2027-01-03T09:00:00+00:00",
        "result": "ok",
        "detail": "",
        "sources": [{"id": "site", "type": "website", "entries": 9, "refused": 0}],
    }
    with (
        sync_playwright() as playwright,
        tempfile.TemporaryDirectory() as folder,
        running_knowledge(Path(folder), kept) as (_stack, origin),
    ):
        browser, page, inside = open_console(playwright, origin, ADMIN_TOKEN)
        try:
            inside.locator('[data-view="knowledge"]').click()
            row = inside.locator("#view-knowledge [data-slot=sources] .source-says").first
            row.wait_for(timeout=15000)
            text = row.inner_text()
            assert re.fullmatch(r"Synced .*2027.*, 9 entries\.", text), text
            assert "{" not in text, text
            seen.append(f"a kept sync result reads as a sentence with a local date: {text}")
        finally:
            browser.close()
    # A service that gives the nightly sync its list says the sync reads a source added here,
    # and Models lists the model that reads Instagram posts.
    with (
        sync_playwright() as playwright,
        tempfile.TemporaryDirectory() as folder,
        running_knowledge(Path(folder), sync_read_key="s" * 40) as (_stack, origin),
    ):
        browser, page, inside = open_console(playwright, origin, ADMIN_TOKEN)
        try:
            inside.locator('[data-view="knowledge"]').click()
            rows = inside.locator("#view-knowledge [data-slot=sources] li.category")
            rows.first.wait_for(timeout=15000)
            inside.get_by_role("button", name="Add a source").click()
            added = rows.nth(3)
            added.get_by_label("Address").fill("https://example.org/library")
            text = added.inner_text()
            assert "Read at the next nightly sync." in text, text
            assert "does not read it" not in text, text
            card = inside.locator("#view-knowledge [data-slot=sources]").inner_text()
            assert "read at the next nightly sync once the version is published" in card, card
            shot(page, "k3-read-at-next-sync")
            seen.append("a source added here says it is read at the next nightly sync")
            rows.nth(2).get_by_role("button", name="Edit source").click()
            rows.nth(2).get_by_role("button", name="Change it on Models").click()
            jobs = inside.locator('#view-models [data-slot="jobs"]')
            model = jobs.get_by_label("Model")
            model.wait_for(timeout=15000)
            assert model.input_value() == "openrouter/example-model"
            listed = jobs.inner_text()
            assert "Instagram account 17841400000000000" in listed, listed
            assert "posts" in listed, listed
            assert "nightly sync with the sync's own key" in listed, listed
            model.fill("openrouter/other-model")
            held = inside.locator("body").evaluate(
                "() => window.InboxDraft.S.draft.knowledge.sources[2].model"
            )
            assert held == "openrouter/other-model", held
            bar = inside.locator("#settings-bar").inner_text()
            assert "Unpublished changes on" in bar, bar
            assert "Models" in bar, bar
            shot(page, "k4-models-jobs")
            seen.append("the Instagram model is a draft field on Models and marks the page changed")
            inside.locator("#settings-bar button", has_text="Check").first.click()
            inside.locator("#settings-report", has_text="The code checks pass").wait_for(
                timeout=15000
            )
            inside.locator("#settings-bar button.primary").click()
            inside.locator("#status.ok", has_text="Version 2").wait_for(timeout=30000)
            listed_by_key = httpx.get(
                f"{origin}/tab/sync/knowledge-sources",
                headers={"Authorization": "Bearer " + "s" * 40},
            ).json()
            assert listed_by_key["version"] == 2, listed_by_key
            posts = next(s for s in listed_by_key["sources"] if s["type"] == "instagram")
            assert posts["model"] == "openrouter/other-model", posts
            seen.append("the model published from Models is the one the sync's list carries")
        finally:
            browser.close()
    return seen


def check_test_page(shots: str | None = None) -> list[str]:
    """Walk the Test page as an administrator: try, keep, add, edit, remove, run, reload, publish.

    Intent (INC-195, part test-page): the page is written for the person who runs the assistant,
    with no file, git or eval and golden words. Try a message names the inbox, says what would
    happen and then the topic, who answers, the knowledge used and the mode; a result judged right
    is kept as a test with the topic and answerer it got. Every test is one row of one table,
    with Add, Edit and Remove, filters, and a run-all button; the last run's count and time come
    back after a reload; the publish review counts what the draft adds, changes and removes.
    A fake judge stands in for the model that grades answers; the classifier and the answers are
    the example's own.
    """
    from unittest import mock

    from playwright.sync_api import sync_playwright

    from inbox_core.evals.judge import Verdict

    seen: list[str] = []

    def shot(page: Any, name: str) -> None:
        if shots:
            page.screenshot(path=f"{shots}/{name}.png", full_page=True)

    hours = "What are your opening hours?"
    ladder = "Can I reserve the ladder for Saturday?"

    def accepts(**_kwargs: Any) -> Verdict:
        return Verdict(True, {}, (), "")

    judge = mock.patch("inbox_core.chatwoot.app.judge_for", return_value=accepts)
    with judge, sync_playwright() as playwright, tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "admin").mkdir()
        with running_quick(root / "admin", golden=False) as (_stack, origin):
            browser, page, inside = open_console(playwright, origin, ADMIN_TOKEN)
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def rename(route: Any) -> None:
                response = route.fetch()
                text = response.text().replace('"Inbox 1"', '"Brambleford front desk"')
                route.fulfill(response=response, body=text)

            page.route("**/tab/assistant/overview", rename)
            try:
                inside.locator("#view-home").wait_for(state="visible", timeout=15000)
                inside.locator('[data-view="test"]').click()
                inside.locator("#tests-empty").wait_for(state="visible", timeout=15000)
                empty = inside.locator("#tests-empty").inner_text()
                assert "no tests yet" in empty, empty
                assert "cannot be published until some exist" in empty, empty
                assert "try a message" in empty, empty
                assert inside.locator("#tests-run").count() == 0
                assert inside.locator("#tests-file").count() == 0
                shot(page, "t1-no-tests")
                seen.append(
                    "with no tests the page says so, what cannot publish, and where to start"
                )

                inside.locator("#try-inbox option", has_text="Brambleford front desk").wait_for(
                    state="attached", timeout=15000
                )
                options = inside.locator("#try-inbox option").all_inner_texts()
                assert options[:2] == [
                    "Any inbox (the assistant's default mode)",
                    "Brambleford front desk",
                ], options
                inside.locator("#try-inbox").select_option(label="Brambleford front desk")
                inside.locator("#try-text").fill(hours)
                inside.locator("#try-button").click()
                inside.locator("#try-result").wait_for(state="visible", timeout=30000)
                outcome = inside.locator("#try-outcome").inner_text()
                facts = inside.locator("#try-facts").inner_text().lower()
                assert outcome, outcome
                for expected in (
                    "topic",
                    "faq",
                    "who answers",
                    "the assistant",
                    "knowledge used",
                    "mode",
                ):
                    assert expected in facts, (expected, facts)
                assert "opening hours" in facts or "hours" in facts, facts
                shot(page, "t2-try-result")
                seen.append(f"Try a message by inbox name: {outcome} / {' | '.join(facts.split())}")

                inside.locator("#try-keep").click()
                inside.locator("#try-kept", has_text="Kept as a test").wait_for(timeout=5000)
                table = inside.locator("#tests-table")
                table.wait_for(state="visible", timeout=5000)
                kept = table.locator("tbody tr").all_inner_texts()
                assert len(kept) == 1, kept
                assert hours in kept[0], kept
                assert "Faq" in kept[0], kept
                assert "The assistant" in kept[0], kept
                assert "Not run yet" in kept[0], kept
                assert (
                    "Unpublished changes on Test" in inside.locator("#settings-count").inner_text()
                )
                assert inside.locator("#tests-empty").count() == 0
                seen.append(
                    "Keep as a test adds a row with the topic and answerer it got, in the draft"
                )

                # A second sorting test that the example's classifier will not send where it says.
                inside.locator("#tests-add").click()
                form = inside.locator("#test-form")
                form.get_by_label("A message a visitor might send").fill(ladder)
                form.get_by_label("It should go to the topic").select_option(label="Faq")
                form.get_by_label("Who should answer").select_option(label="The assistant")
                form.get_by_role("button", name="Add the test").click()
                refused = inside.locator("#test-form [role=alert]").inner_text()
                assert "must mention" in refused, refused
                form.get_by_label("The answer must mention").fill("Wednesdays")
                form.get_by_role("button", name="Add the test").click()
                assert inside.locator("#tests-table tbody tr").count() == 2
                gaps = inside.locator("#tests-gaps").inner_text()
                assert "No test for: Membership" in gaps, gaps
                assert "must mention" in gaps, gaps
                seen.append("the page says in words what stops the tests being scored together")

                # An empty answer check is refused with a sentence and keeps what was typed.
                inside.locator("#tests-add").click()
                form = inside.locator("#test-form")
                form.get_by_label("Ask it at every publish").check()
                form.get_by_label("The question").fill(hours)
                form.get_by_role("button", name="Add the test").click()
                problem = inside.locator("#test-form [role=alert]").inner_text()
                assert "phrase" in problem, problem
                assert (
                    inside.locator("#test-form").get_by_label("The question").input_value() == hours
                )
                form.get_by_label("The answer must contain").fill("Wednesdays")
                form.get_by_role("button", name="Add the test").click()
                assert inside.locator("#tests-table tbody tr").count() == 3
                seen.append(
                    "an empty answer check is refused in words; the form keeps the question"
                )

                # At most three answer checks.
                for number in (2, 3):
                    inside.locator("#tests-add").click()
                    form = inside.locator("#test-form")
                    form.get_by_label("Ask it at every publish").check()
                    form.get_by_label("The question").fill(f"{hours} ({number})")
                    form.get_by_label("The answer must contain").fill("Saturdays")
                    form.get_by_role("button", name="Add the test").click()
                inside.locator("#tests-add").click()
                assert (
                    inside.locator("#test-form")
                    .get_by_label("Ask it at every publish")
                    .is_disabled()
                )
                assert "Already 3" in inside.locator("#test-form").inner_text()
                inside.get_by_role("button", name="Cancel").click()
                seen.append("a fourth answer check is not offered: the box is off and says why")

                filters = {
                    "All": 5,
                    "Failed": 0,
                    "Asked at every publish": 3,
                }
                for name, count in filters.items():
                    inside.get_by_role("button", name=re.compile(f"^{name} \\(")).click()
                    assert inside.locator("#tests-table tbody tr").count() in (count, 0), name
                    text = inside.get_by_role(
                        "button", name=re.compile(f"^{name} \\(")
                    ).inner_text()
                    assert text == f"{name} ({count})", text
                inside.get_by_role("button", name=re.compile("^All \\(")).click()
                seen.append("the filters count: All 5, Failed 0, Asked at every publish 3")

                # Edit then remove.
                row = inside.locator("#tests-table tbody tr", has_text=ladder)
                row.get_by_role("button", name=re.compile("^Edit")).click()
                edit = inside.locator("#test-form")
                edit.get_by_label("It should go to the topic").select_option(label="Reservation")
                edit.get_by_role("button", name="Save the change").click()
                row = inside.locator("#tests-table tbody tr", has_text=ladder)
                assert "Reservation" in row.inner_text(), row.inner_text()
                inside.locator("#tests-table tbody tr", has_text="(3)").get_by_role(
                    "button", name=re.compile("^Remove")
                ).click()
                assert inside.locator("#tests-table tbody tr").count() == 4
                seen.append("Edit changes a row in place and Remove drops one")

                # The single-question form of [smoke] (the demo's) is rebuilt on every read: its
                # row must still open for Edit and leave for Remove.
                inside.locator("body").evaluate(
                    """() => {
                        const D = window.InboxDraft;
                        window.keptSmoke = D.clone(D.get(["smoke"]));
                        D.put(["smoke"], {
                            question: "When are you open?",
                            answer_contains: ["x"]
                        });
                        D.touched(true);
                    }"""
                )
                single = inside.locator("#tests-table tbody tr", has_text="When are you open?")
                single.get_by_role("button", name=re.compile("^Edit")).click()
                inside.locator("#test-form").get_by_label("The question", exact=True).fill(
                    "When do you open?"
                )
                inside.get_by_role("button", name="Save the change").click()
                single = inside.locator("#tests-table tbody tr", has_text="When do you open?")
                assert single.count() == 1
                single.get_by_role("button", name=re.compile("^Remove")).click()
                assert inside.locator("#tests-table tbody tr", has_text="open?").count() == 0
                inside.locator("body").evaluate(
                    """() => {
                        window.InboxDraft.put(["smoke"], window.keptSmoke);
                        window.InboxDraft.touched(true);
                    }"""
                )
                seen.append(
                    "an answer check kept as the single [smoke] question can be edited and removed"
                )

                # Removing an earlier answer check keeps the open form on its own question.
                checks = inside.locator('#tests-table tr[data-kind="check"]')
                assert checks.count() == 2, checks.count()
                checks.nth(1).get_by_role("button", name=re.compile("^Edit")).click()
                checks.nth(0).get_by_role("button", name=re.compile("^Remove")).click()
                shifted = inside.locator("#test-form").get_by_label("The question", exact=True)
                assert shifted.input_value() == f"{hours} (2)", shifted.input_value()
                shifted.fill("Do you open on Sundays?")
                inside.get_by_role("button", name="Save the change").click()
                after = inside.locator('#tests-table tr[data-kind="check"]').all_inner_texts()
                assert len(after) == 1, after
                assert "Sundays" in after[0], after
                assert hours not in after[0], after
                inside.locator("body").evaluate(
                    """() => {
                        window.InboxDraft.put(["smoke"], window.keptSmoke);
                        window.InboxDraft.touched(true);
                    }"""
                )
                seen.append(
                    "removing an earlier answer check keeps the open form on its own question"
                )

                # The words for a run that scored no sorting test, from what the service read back.
                def last_run_says(check: dict[str, Any]) -> str:
                    body = {
                        "last_run": {
                            "id": "r1",
                            "status": "done",
                            "digest": "d",
                            "started_at": "2026-01-01T00:00:00Z",
                            "check": check,
                        },
                        "digest": "d",
                    }
                    page.route(
                        "**/tab/assistant/settings/tests",
                        lambda route: route.fulfill(json=body),
                    )
                    inside.locator("body").evaluate(
                        "() => [...window.InboxDraft.S.goldenDone].forEach((read) => read())"
                    )
                    page.wait_for_timeout(500)
                    page.unroute("**/tab/assistant/settings/tests")
                    return str(inside.locator("#view-test").inner_text())

                base = {"name": "golden_set", "status": "failed", "cases": [], "answer_checks": []}
                words = {
                    "has no cases": (
                        {
                            **base,
                            "detail": "The golden set does not fit the draft.",
                            "problems": ["category 'faq' has no cases"],
                        },
                        "every topic needs a test",
                    ),
                    "expired": (
                        {
                            **base,
                            "detail": "The golden-set test did not finish; start it again.",
                            "problems": [],
                        },
                        "the run did not finish",
                    ),
                    "no judge": (
                        {
                            **base,
                            "detail": "This service has no judge to score answers.",
                            "problems": [],
                        },
                        "no judge",
                    ),
                }
                for name, (check, expected) in words.items():
                    said = last_run_says(check)
                    assert f"Not scored: {expected}" in said or expected in said, (name, said)
                    assert "see the note above" not in said, said
                seen.append(
                    "an unscored run says its cause: a topic with no test, an expired run, no judge"
                )

                # What Try says off the model path and what Keep saves, from stood-in answers.
                tried_body = {
                    "outcome": "would_hand_off",
                    "outcome_text": "Would be handed to a person.",
                    "mode": "auto",
                    "origin": "",
                    "steps": [],
                    "reply": "",
                    "disclosure": "",
                    "topic": "",
                    "language": "",
                    "tier": "",
                    "unsorted": "it was stopped by the length guard before the model was asked",
                    "unsure": False,
                    "signals": [],
                    "knowledge": [],
                }
                page.route("**/tab/assistant/try", lambda route: route.fulfill(json=tried_body))
                inside.locator("#try-text").fill("x" * 5)
                inside.locator("#try-button").click()
                inside.locator("#try-facts", has_text="Who answers").wait_for()
                facts = inside.locator("#try-facts").inner_text()
                assert "A person on your team" in facts, facts
                assert "length guard" in facts, facts
                assert not inside.locator("#try-keep").is_visible()

                def keep_after_try(body: dict[str, Any], text: str) -> tuple[dict[str, Any], str]:
                    page.route("**/tab/assistant/try", lambda route: route.fulfill(json=body))
                    inside.locator("#try-text").fill(text)
                    inside.locator("#try-button").click()
                    inside.locator("#try-keep:not([disabled])").wait_for()
                    inside.locator("#try-text").fill("typed after the answer came")
                    inside.locator("#try-keep").click()
                    page.unroute("**/tab/assistant/try")
                    made = inside.locator("body").evaluate(
                        "() => window.InboxDraft.S.cases[window.InboxDraft.S.cases.length - 1]"
                    )
                    return made, inside.locator("#try-kept").inner_text()

                page.unroute("**/tab/assistant/try")
                # A language the draft does not list: kept as 'other' with the answerer it got.
                foreign = {
                    **tried_body,
                    "outcome": "would_hand_off",
                    "topic": "faq",
                    "language": "xx",
                    "tier": "needs_admin",
                    "unsorted": "",
                }
                kept, said = keep_after_try(foreign, "Hola, a que hora abren")
                assert kept["text"] == "Hola, a que hora abren", kept
                assert (kept["language"], kept["expected_tier"]) == ("other", "needs_admin"), kept
                assert "unsure" not in said, said
                row = inside.locator("#tests-table tbody tr", has_text="Hola, a que hora abren")
                assert "Another language" in row.inner_text(), row.inner_text()
                row.get_by_role("button", name=re.compile("^Remove")).click()
                # Only low confidence handed it to a person: kept with the answerer the rules give.
                doubtful = {**foreign, "language": "en", "unsure": True}
                kept, said = keep_after_try(doubtful, "Is the ladder free to use")
                assert kept["text"] == "Is the ladder free to use", kept
                assert (kept["language"], kept["expected_tier"]) == ("en", "auto_answer"), kept
                assert "model was unsure" in said, said
                inside.locator("#tests-table tbody tr", has_text="Is the ladder free").get_by_role(
                    "button", name=re.compile("^Remove")
                ).click()
                seen.append(
                    "Try names a person for a guard stop; Keep stores the tried text and 'other'"
                )
                review = inside.locator("#settings-tests-changed").inner_text()
                assert review == "Tests in this draft: 4 added, 0 changed, 0 removed.", review
                seen.append(f"the publish review counts them: {review}")

                shot(page, "t3-tests")
                inside.locator("#settings-bar button.primary").click()
                inside.locator("#status.ok", has_text="Version 2").wait_for(timeout=30000)
                assert inside.locator("#settings-tests-changed").count() == 0
                token = session_for(origin, ADMIN_TOKEN)
                head = {"Authorization": f"Bearer {token}", "Origin": origin}
                live = httpx.get(f"{origin}/tab/assistant/settings", headers=head).json()
                assert len(live["golden_cases"]) == 2
                assert len(live["settings"]["smoke"]["questions"]) == 2
                seen.append(
                    "Publish saved the tests with the version: 2 sorting tests, 2 answer checks"
                )

                assert errors == [], errors
            except Exception:
                if shots:
                    page.screenshot(path=f"{shots}/failure.png", full_page=True)
                raise
            finally:
                browser.close()
    return seen


def check_test_run(shots: str | None = None) -> list[str]:
    """Run every test, keep the result, and count a mixed change, with the example's own tests.

    Intent (INC-195, part test-page): the run-all button says how many tests and that it calls the
    model; each row then says what it got, in words; the service keeps the last run's count and
    time, so a reload shows them again; the publish review counts what a draft adds, changes and
    removes; the page uses none of the words eval, golden, git or file; an agent is refused.
    """
    from unittest import mock

    from playwright.sync_api import sync_playwright

    from inbox_core.evals.judge import Verdict

    seen: list[str] = []

    def shot(page: Any, name: str) -> None:
        if shots:
            page.screenshot(path=f"{shots}/{name}.png", full_page=True)

    hours = "What are your opening hours?"
    ladder = "Can I reserve the ladder for Saturday?"

    def accepts(**_kwargs: Any) -> Verdict:
        return Verdict(True, {}, (), "")

    judge = mock.patch("inbox_core.chatwoot.app.judge_for", return_value=accepts)
    with judge, sync_playwright() as playwright, tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "golden").mkdir()
        with running_quick(root / "golden") as (_stack, origin):
            browser, page, inside = open_console(playwright, origin, ADMIN_TOKEN)
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                inside.locator("#view-home").wait_for(state="visible", timeout=15000)
                inside.locator('[data-view="test"]').click()
                inside.locator("#tests-table").wait_for(state="visible", timeout=15000)
                assert inside.locator("#tests-table tbody tr").count() == 43
                assert inside.locator("#tests-empty").count() == 0
                assert inside.locator("#tests-gaps").count() == 0
                origin_note = inside.locator("#tests-file").inner_text()
                assert (
                    "The sorting tests came from your organisation's test file, imported "
                    in origin_note
                )
                assert "replace the sorting tests kept here" in origin_note
                assert "stay in History" in origin_note
                seen.append("a client with a test set shows its 43 sorting tests as rows")

                inside.locator("#tests-add").click()
                form = inside.locator("#test-form")
                form.get_by_label("A message a visitor might send").fill(ladder)
                form.get_by_label("It should go to the topic").select_option(label="Faq")
                form.get_by_label("Who should answer").select_option(label="The assistant")
                form.get_by_label("The answer must mention").fill("Wednesdays")
                form.get_by_role("button", name="Add the test").click()
                inside.locator("#tests-add").click()
                form = inside.locator("#test-form")
                form.get_by_label("Ask it at every publish").check()
                form.get_by_label("The question", exact=True).fill(hours)
                form.get_by_label("The answer must contain").fill("Wednesdays")
                form.get_by_role("button", name="Add the test").click()

                run = inside.locator("#tests-run")
                assert run.inner_text() == "Run all 45 tests", run.inner_text()
                assert "Calls the model for 45 tests" in inside.locator("#view-test").inner_text()
                assert inside.locator("#tests-last").inner_text().startswith("No run yet")
                run.click()
                inside.locator("#tests-last", has_text="Last run").wait_for(timeout=90000)
                last = inside.locator("#tests-last").inner_text()
                assert "45 tests" in last, last
                assert "failed" in last, last
                rows = inside.locator("#tests-table tbody tr").all_inner_texts()
                wrong = next(r for r in rows if ladder in r)
                assert "Got the topic Reservation" in wrong, wrong
                assert sum("Right:" in r for r in rows) >= 30, len(rows)
                assert sum("Answered with every phrase" in r for r in rows) == 1
                shot(page, "t4-after-run")
                seen.append(f"Run all: {last} The row that differs says what it got.")

                failed = inside.get_by_role("button", name=re.compile("^Failed \\(")).inner_text()
                inside.get_by_role("button", name=re.compile("^Failed \\(")).click()
                shown = inside.locator("#tests-table tbody tr").count()
                assert failed == f"Failed ({shown})", (failed, shown)
                assert ladder in inside.locator("#tests-table").inner_text()
                inside.get_by_role("button", name=re.compile("^All \\(")).click()
                seen.append(f"the Failed filter holds only the tests that failed: {failed}")

                inside.locator("#settings-bar button.primary").click()
                inside.locator("#status.ok", has_text="Version 2").wait_for(timeout=30000)

                # The service keeps the last run: a reload shows it again, row by row.
                page.reload()
                inside.locator('[data-view="test"]').click()
                inside.locator("#tests-last", has_text="Last run").wait_for(timeout=15000)
                stale = "Your tests have changed since"
                kept = inside.locator("#tests-last").inner_text()
                assert stale not in last, last
                assert kept == last, (kept, last)
                row = inside.locator("#tests-table tbody tr", has_text=ladder)
                assert "Got the topic Reservation" in row.inner_text(), row.inner_text()
                shot(page, "t5-after-reload")
                changed_note = inside.locator("#tests-file").inner_text()
                assert "last imported" in changed_note, changed_note
                assert "the sorting tests here have changed since" in changed_note, changed_note
                assert "came from" not in changed_note, changed_note
                seen.append(
                    "after a reload the last run's count, time and per-test results are back"
                )

                # Add one, change one, remove one: the review counts each.
                inside.locator("#tests-add").click()
                form = inside.locator("#test-form")
                form.get_by_label("A message a visitor might send").fill("Do you run a workshop?")
                form.get_by_label("The answer must mention").fill("workshop")
                form.get_by_role("button", name="Add the test").click()
                row.get_by_role("button", name=re.compile("^Edit")).click()
                inside.locator("#test-form").get_by_label("A message a visitor might send").fill(
                    "Can I reserve the ladder for Sunday?"
                )
                inside.get_by_role("button", name="Save the change").click()
                inside.locator("#tests-table tbody tr").first.get_by_role(
                    "button", name=re.compile("^Remove")
                ).click()
                review = inside.locator("#settings-tests-changed").inner_text()
                assert review == "Tests in this draft: 1 added, 1 changed, 1 removed.", review
                assert stale in inside.locator("#tests-last").inner_text()
                shot(page, "t6-mixed-change")
                seen.append(f"the review counts a mixed change: {review}")

                text = inside.locator("#view-test").inner_text()
                # The note about the organisation's test file names it on purpose
                # (INC-195, part tests-from-file); nothing else on the page may.
                text = text.replace(inside.locator("#tests-file").inner_text(), "")
                for banned in ("eval", "golden", "git", "file", "toml", "pipeline"):
                    assert not re.search(rf"\b{banned}", text, re.IGNORECASE), (banned, text)
                seen.append("the page uses none of the words eval, golden, git or file")

                agent = session_for(origin, AGENT_TOKEN)
                refused = httpx.get(
                    f"{origin}/tab/assistant/settings/tests",
                    headers={"Authorization": f"Bearer {agent}", "Origin": origin},
                )
                assert refused.status_code == 403, refused.status_code
                seen.append("an agent is refused the last-run read with 403")
                assert errors == [], errors
            except Exception:
                if shots:
                    page.screenshot(path=f"{shots}/failure.png", full_page=True)
                raise
            finally:
                browser.close()
    return seen


def check_suggestions_switch(shots: str | None = None) -> list[str]:
    """An administrator turns suggested answers on in Knowledge, then off.

    Intent (INC-212): Turn on states what is sent and the privacy wording, needs the tick, runs
    from the publish and records who confirmed; Turn off stops it at the next publish.
    """
    from playwright.sync_api import sync_playwright

    seen: list[str] = []

    def shot(page: Any, name: str) -> None:
        if shots:
            page.screenshot(path=f"{shots}/{name}.png", full_page=True)

    def published(origin: str) -> dict[str, Any]:
        token = session_for(origin, ADMIN_TOKEN)
        head = {"Authorization": f"Bearer {token}", "Origin": origin}
        found: dict[str, Any] = httpx.get(f"{origin}/tab/assistant/settings", headers=head).json()
        return found

    with (
        sync_playwright() as playwright,
        tempfile.TemporaryDirectory() as folder,
        running_knowledge(
            Path(folder), history_token=AGENT_TOKEN, suggester=FakeSuggester(), suggestions=False
        ) as (_stack, origin),
    ):
        browser, page, inside = open_console(playwright, origin, ADMIN_TOKEN)
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            inside.locator('[data-view="knowledge"]').wait_for(timeout=15000)
            inside.locator('[data-view="knowledge"]').click()
            card = inside.locator("#view-knowledge [data-slot=suggest]")
            card.get_by_text("Off. Nothing from your team's replies").wait_for(timeout=15000)
            card.get_by_role("button", name="Turn on").click()
            text = card.inner_text()
            for line in (
                "The visitor's question the assistant could not answer.",
                "The reply your team wrote to it.",
                "Add this to your published privacy wording first",
                "to our AI model provider",
            ):
                assert line in text, (line, text)
            confirm = card.get_by_role("button", name="Turn on", exact=True)
            assert confirm.is_disabled()
            assert card.get_by_label("Reader key").count() == 0, "the server holds a key"
            card.get_by_role("button", name="Not now").click()
            card.get_by_text("Off. Nothing from your team's replies").wait_for(timeout=15000)
            assert inside.locator("#settings-bar button.primary").is_disabled()
            card.get_by_role("button", name="Turn on").click()
            if shots:
                card.evaluate("node => node.scrollIntoView({block: 'start'})")
                page.screenshot(path=f"{shots}/s1-turn-on-asks.png")
            seen.append(
                "Turn on states what is sent and the wording, and its button waits for the tick"
            )

            card.get_by_label("My published privacy wording says this.").check()
            assert not confirm.is_disabled()
            confirm.click()
            card.get_by_text("Will turn on when you publish").wait_for(timeout=15000)
            assert published(origin)["settings"].get("suggestions") is None
            inside.locator("#settings-bar button.primary").click()
            inside.locator("#status.ok", has_text="Version 2").wait_for(timeout=30000)
            recorded = published(origin)["settings"]["suggestions"]
            assert recorded["enabled"] is True, recorded
            assert recorded["confirmed_by"] == "chatwoot-user:1", recorded
            assert recorded["confirmed_at"], recorded
            card.get_by_text("Confirmed by Chatwoot user 1 on").wait_for(timeout=15000)
            assert inside.locator("#suggestions-state").inner_text() == "On"
            if shots:
                card.evaluate("node => node.scrollIntoView({block: 'start'})")
                page.screenshot(path=f"{shots}/s2-turned-on.png")
            seen.append(
                "the publish turned it on, recorded who confirmed and when, and the card says so"
            )

            card.get_by_role("button", name="Turn off").click()
            card.get_by_text("Will turn off when you publish").wait_for(timeout=15000)
            assert "Off. Nothing" not in card.inner_text()
            card.get_by_role("button", name="Keep on").click()
            card.get_by_text("Confirmed by Chatwoot user 1 on").wait_for(timeout=15000)
            assert inside.locator("#settings-bar button.primary").is_disabled()
            card.get_by_role("button", name="Turn off").click()
            inside.locator("#settings-bar button.primary").click()
            inside.locator("#status.ok", has_text="Version 3").wait_for(timeout=30000)
            assert not published(origin)["settings"].get("suggestions", {}).get("enabled")
            card.get_by_text("Off. Nothing from your team's replies").wait_for(timeout=15000)
            seen.append("Turn off and a publish stop it and the card reads Off again")
            assert errors == [], errors
        except Exception:
            if shots:
                page.screenshot(path=f"{shots}/failure.png")
            raise
        finally:
            browser.close()
    return seen


def check_suggestions_key_field() -> list[str]:
    """Where the server holds no reader key, the card asks for it, before and after Turn on.

    Intent (INC-212): a server holding no key needs it typed with the publish, so the card shows
    the field, and keeps it after Turn on so a refused publish can be fixed in place.
    """
    from playwright.sync_api import sync_playwright

    with (
        sync_playwright() as playwright,
        tempfile.TemporaryDirectory() as folder,
        running_knowledge(Path(folder), suggester=FakeSuggester(), suggestions=False) as (
            _stack,
            origin,
        ),
    ):
        browser, _page, inside = open_console(playwright, origin, ADMIN_TOKEN)
        try:
            inside.locator('[data-view="knowledge"]').click()
            card = inside.locator("#view-knowledge [data-slot=suggest]")
            card.get_by_role("button", name="Turn on").click()
            card.get_by_label("Reader key").wait_for(timeout=15000)
            card.get_by_label("My published privacy wording says this.").check()
            card.get_by_role("button", name="Turn on", exact=True).click()
            card.get_by_text("Will turn on when you publish").wait_for(timeout=15000)
            card.get_by_label("Reader key").wait_for(timeout=15000)
        finally:
            browser.close()
    return ["a server with no reader key shows the field before and after Turn on"]


@contextmanager
def running_channels(tmp_path: Path) -> Iterator[tuple[Stack, str, Any]]:
    """The service with a step-broker stand-in listing a website chat and a Messenger inbox.

    The host keeps every Messenger inbox (inbox 2) on Auto. The saved version has no mode for
    every channel, the website chat on Auto, and a mode for an inbox (9) Chatwoot does not list.
    """
    import shutil

    from inbox_core.examples.demo import EXAMPLE_DIR
    from tests.chatwoot.test_chatwoot_side import (
        BOT_URL,
        ROOT,
        Account,
        step_broker,
        steps_for,
    )

    account = Account()
    # A third inbox, held by the host for itself alone, beside Messenger held by its channel kind.
    account.inboxes.append({"id": 3, "name": "Shop email", "channel_type": "Channel::Email"})
    socket_folder = Path(tempfile.mkdtemp(prefix="ic-"))
    state = tmp_path / "state"
    state.mkdir()
    broker = step_broker.Broker(
        account.http,
        account=1,
        bot_url=BOT_URL,
        icons_dir=ROOT / "deploy" / "chatwoot" / "agent_icons",
        secrets_file=state / "step-secrets.json",
    )
    path = str(socket_folder / "s.sock")
    brokered = step_broker.make_server(broker, path, os.geteuid())
    threading.Thread(target=brokered.serve_forever, daemon=True).start()
    port = free_port()
    origin = f"http://127.0.0.1:{port}"
    config = tmp_path / "client.toml"
    text = (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
    # No version-wide mode, so an inbox with no mode of its own runs Off until one is picked.
    assert '\nmode = "draft"\n' in text
    text = text.replace('\nmode = "draft"\n', "\n", 1)
    config.write_text(text + '\n[delivery.inboxes]\n1 = "auto"\n9 = "draft"\n', encoding="utf-8")
    stack = build_stack(
        tmp_path,
        env={
            "INBOX_CORE_CONFIG": str(config),
            "INBOX_CORE_MODE": "",
            "INBOX_CORE_MODE_CHANNELS": "messenger=auto",
            "INBOX_CORE_MODE_INBOXES": "3=draft",
        },
        chatwoot_origin=CHATWOOT_ORIGIN,
        public_origin=origin,
        host_steps=steps_for(path),
    )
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
        yield stack, origin, account
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        stack.parts.store.close()
        brokered.shutdown()
        brokered.server_close()
        shutil.rmtree(socket_folder, ignore_errors=True)


def check_channels(shots: str | None = None) -> list[str]:
    """The Channels page as an administrator uses it: one table, a mode per inbox, who is told.

    Intent (INC-195, part channels-page): one table lists every Chatwoot inbox by name and channel
    kind with the assistant on or off and its mode; an inbox the host keeps on a mode says so and
    cannot be changed; no inbox is typed as a number; Who is told names Chatwoot's rule first and
    folds inbox-core's own notices beneath it, with secrets typed as before.
    """
    from playwright.sync_api import sync_playwright

    seen: list[str] = []

    def shot(page: Any, name: str) -> None:
        if shots:
            page.screenshot(path=f"{shots}/{name}.png", full_page=True)

    with sync_playwright() as playwright, tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        with running_channels(root) as (_stack, origin, account):
            browser, page, inside = open_console(playwright, origin, ADMIN_TOKEN)
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            # The sign-in list is held back to see the page before it arrives, and the step broker
            # is made unreachable to see the page without it.
            held_lists: list[Any] = []
            page.route("**/tab/assistant/overview", lambda route: held_lists.append(route))

            def broker_out(route: Any) -> None:
                route.fulfill(
                    content_type="application/json",
                    body='{"available": false, "problem": "No step broker.", "account": 1,'
                    ' "bot": null, "inboxes": [], "secrets": []}',
                )

            page.route("**/tab/assistant/settings/chatwoot", broker_out)
            try:
                inside.locator('[data-view="channels"]').click()
                table = inside.locator("#view-channels table")
                table.wait_for(timeout=15000)
                assert table.get_attribute("data-list") == "loading"
                stale = inside.locator("#view-channels tr[data-inbox='9']")
                stale.wait_for(timeout=15000)
                assert "does not list" not in stale.inner_text(), stale.inner_text()
                assert stale.get_by_role("button", name="Remove").count() == 0
                seen.append("before the inbox list is read no saved mode is called unlisted")
                for _ in range(100):
                    if held_lists:
                        break
                    page.wait_for_timeout(100)
                held_lists.pop().continue_()
                inside.locator("#view-channels table[data-list=loaded]").wait_for(timeout=15000)
                own = inside.locator("#view-channels tr[data-inbox='1']")
                assert "Not shown" in own.inner_text(), own.inner_text()
                modes = own.get_by_label("Mode for Inbox 1").locator("option").all_inner_texts()
                assert modes == ["Off", "Draft", "Auto"], modes
                seen.append("with no step broker the mode list offers Off, since no switch exists")
                page.unroute("**/tab/assistant/settings/chatwoot")
                page.unroute("**/tab/assistant/overview")
                page.reload()
                inside.locator('[data-view="channels"]').click()
                inside.locator("#view-channels table[data-list=loaded]").wait_for(timeout=15000)
                table = inside.locator("#view-channels table")
                rows = {n: inside.locator(f"#view-channels tr[data-inbox='{n}']") for n in "1239"}
                for row in rows.values():
                    row.wait_for(timeout=15000)
                headings = [t.strip() for t in table.locator("th[scope=col]").all_inner_texts()]
                assert headings == ["Inbox", "Channel", "Assistant", "Mode"], headings
                assert "Website" in rows["1"].inner_text(), rows["1"].inner_text()
                assert "Website chat" in rows["1"].inner_text()
                assert "Messenger" in rows["2"].inner_text()
                assert rows["1"].get_by_label("Assistant answers Website").is_checked()
                assert rows["1"].get_by_label("Mode for Website").input_value() == "auto"
                assert inside.locator("#view-channels h2", has_text="Delivery mode").count() == 0
                assert (
                    inside.locator("#view-channels h2", has_text="Inboxes right now").count() == 0
                )
                seen.append("one table lists each inbox by name and channel with on/off and mode")
                shot(page, "c1-channels")

                held = rows["2"].inner_text()
                assert "The host keeps every Messenger inbox on Auto" in held, held
                assert rows["2"].locator("select, button").count() == 0, held
                one = rows["3"].inner_text()
                assert "The host keeps this inbox on Draft" in one, one
                assert rows["3"].locator("select, button").count() == 0, one
                assert rows["2"].get_by_label("Assistant answers Messenger").is_checked()
                seen.append(f"a host-kept inbox says so, its mode fixed, its switch kept: {held!r}")
                assert "An inbox Chatwoot does not list" in rows["9"].inner_text()
                assert (
                    inside.locator("#view-channels [data-slot=answers] input[type=text]").count()
                    == 0
                )
                seen.append("no field takes an inbox number; a stale mode shows as its own row")

                # Draft for the website chat, published as one version (a narrowing change).
                rows["1"].get_by_label("Mode for Website").select_option("draft")
                count = inside.locator("#settings-count").inner_text()
                assert "Channels" in count, count
                inside.locator("#settings-bar button", has_text="Check").first.click()
                inside.locator("#settings-report", has_text="The code checks pass").wait_for(
                    timeout=15000
                )
                inside.locator("#settings-bar button.primary").click()
                inside.locator("#status.ok", has_text="Version 2").wait_for(timeout=30000)
                token = session_for(origin, ADMIN_TOKEN)
                head = {"Authorization": f"Bearer {token}", "Origin": origin}
                live = httpx.get(f"{origin}/tab/assistant/settings", headers=head).json()
                assert live["settings"]["delivery"]["inboxes"] == {"1": "draft", "9": "draft"}
                assert account.attached.get(1) == 7
                seen.append(
                    "Draft on the website chat published as version 2 with the bot still on"
                )

                # Off detaches the bot; the stale row goes; the saved mode stays.
                rows["1"].get_by_label("Assistant answers Website").uncheck()
                assert rows["1"].get_by_label("Mode for Website").is_disabled()
                rows["9"].get_by_role("button", name="Remove the mode saved for inbox 9").click()
                # The host keeps Messenger on a mode, yet its switch works as it always did.
                rows["2"].get_by_label("Assistant answers Messenger").uncheck()
                inside.locator("#settings-bar button", has_text="Check").first.click()
                inside.locator("#settings-report", has_text="The code checks pass").wait_for(
                    timeout=15000
                )
                inside.locator("#settings-bar button.primary").click()
                inside.locator("#status.ok", has_text="Version 3").wait_for(timeout=30000)
                live = httpx.get(f"{origin}/tab/assistant/settings", headers=head).json()
                assert live["settings"]["delivery"]["inboxes"] == {"1": "draft"}
                assert sorted(account.attached) == []
                # Attaching the host-kept inbox again saves no mode for it: only its mode is fixed.
                rows["2"].get_by_label("Assistant answers Messenger").check()
                assert rows["2"].locator("select").count() == 0
                saved = inside.locator("body").evaluate(
                    "() => window.InboxDraft.S.draft.delivery.inboxes || {}"
                )
                assert "2" not in saved, saved
                seen.append(
                    "Off detached the bot from the website chat and from the host-kept Messenger "
                    "inbox, with no mode saved for either; Remove dropped the stale row"
                )
                rows["1"].get_by_label("Assistant answers Website").check()
                assert rows["1"].get_by_label("Mode for Website").input_value() == "draft"
                # Letting the assistant send on its own still goes through the golden-set test.
                rows["1"].get_by_label("Mode for Website").select_option("auto")
                inside.locator("#settings-bar button", has_text="Check").first.click()
                inside.locator(
                    "#settings-bar button.primary", has_text="Run the tests and publish"
                ).wait_for(timeout=15000)
                shot(page, "c2-channels-edited")
                inside.locator("#settings-bar button", has_text="Discard changes").click()
                inside.locator("#settings-count", has_text="Nothing changed").wait_for(
                    timeout=15000
                )

                # Who is told: Chatwoot's rule first, inbox-core's own notices folded and off.
                told = inside.locator("#view-channels .card--draft", has_text="Who is told")
                text = told.inner_text()
                assert "inbox-core hand-off" in text, text
                assert "Chatwoot tells whoever" in text, text
                assert "INBOX_CORE_ASSIGNEE_ID" in text, text
                assert "told only when Chatwoot gives the conversation" in text, text
                assert "nobody is told" in text, text
                if shots:
                    told.screenshot(path=f"{shots}/who-is-told-rebased.png")
                link = told.get_by_role("link", name="Open Chatwoot's Automation page")
                assert link.get_attribute("href") == (
                    f"{CHATWOOT_ORIGIN}/app/accounts/1/settings/automation/list"
                ), link.get_attribute("href")
                summary = told.locator("details > summary")
                assert summary.inner_text().strip() == "Also tell a place outside Chatwoot Off"
                summary.click()
                assert "same hand-offs and held drafts" in told.locator("details").inner_text()
                address = told.get_by_label("Where to send them")
                address.fill("inboxcoretest://${TEAM_HOOK}/")
                address.blur()
                secret = told.get_by_label("Secret for ${TEAM_HOOK}")
                secret.wait_for(timeout=15000)
                assert told.locator("details > summary").inner_text().strip().endswith("On")
                secret.fill("hooks.example.com")
                for name in ("Hand-offs", "Held drafts", "Reminders"):
                    assert told.get_by_label(name).count() == 1, name
                shot(page, "c3-who-is-told")
                inside.locator("#settings-bar button", has_text="Check").first.click()
                inside.locator("#settings-report", has_text="The code checks pass").wait_for(
                    timeout=15000
                )
                inside.locator("#settings-bar button.primary").click()
                inside.locator("#status.ok", has_text="Version 4").wait_for(timeout=30000)
                live = httpx.get(f"{origin}/tab/assistant/settings", headers=head).json()
                assert live["settings"]["notifications"]["urls"] == [
                    "inboxcoretest://${TEAM_HOOK}/"
                ]
                assert "hooks.example.com" not in str(live["settings"])
                side = httpx.get(f"{origin}/tab/assistant/settings/chatwoot", headers=head).json()
                assert side["account"] == 1
                assert [s["name"] for s in side["secrets"]] == ["TEAM_HOOK"]
                seen.append(
                    "a place outside Chatwoot and its secret published; the version keeps the name"
                )
                assert errors == [], errors
            except Exception:
                if shots:
                    page.screenshot(path=f"{shots}/failure.png")
                raise
            finally:
                browser.close()
    return seen


@contextmanager
def running_home(
    tmp_path: Path,
    text: str,
    *,
    mode: str = "auto",
    status: dict[str, Any] | None = None,
    golden: bool = False,
    waiting: int = 0,
) -> Iterator[tuple[Stack, str]]:
    """The service on a client file of the caller's own, with what Home reads made as asked.

    ``status`` is a kept sync result, ``golden`` gives the example's own sorting tests and
    ``waiting`` is how many suggested answers wait for review.
    """
    from inbox_core.examples.demo import EXAMPLE_DIR

    port = free_port()
    origin = f"http://127.0.0.1:{port}"
    config = tmp_path / "client.toml"
    config.write_text(text, encoding="utf-8")
    env = {"INBOX_CORE_CONFIG": str(config)}
    if golden:
        env["INBOX_CORE_GOLDEN"] = str(EXAMPLE_DIR / "golden.toml")
    if status is not None:
        (tmp_path / "status.json").write_text(json.dumps(status), encoding="utf-8")
        env["INBOX_CORE_KNOWLEDGE_STATUS"] = str(tmp_path / "status.json")
    suggester = FakeSuggester()
    stack = build_stack(
        tmp_path,
        mode=mode,
        env=env,
        history_token=AGENT_TOKEN,
        suggester=suggester,
        chatwoot_origin=CHATWOOT_ORIGIN,
        public_origin=origin,
    )
    if waiting:
        made(stack, suggester, 20)
    if waiting > 1:
        made(stack, suggester, 21, **DEPOSIT)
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


def home_steps(inside: Any) -> dict[str, bool]:
    """Each setup step on Home, by its key, and whether it is ticked."""
    rows = inside.locator("#home-setup-list li")
    return {
        str(row.get_attribute("data-step")): row.get_attribute("data-done") == "true"
        for row in rows.all()
    }


def home_needs(inside: Any) -> list[str]:
    """The text of each Needs you row."""
    return [
        row.locator(".rows__main").inner_text()
        for row in inside.locator("#home-needs-list li").all()
    ]


def reopen_home(inside: Any) -> None:
    reopen(inside, "home", "#home-setup-list")
    # Attached, not visible: at six of six the list is folded away.
    inside.locator("#home-setup-list li").first.wait_for(state="attached", timeout=15000)


def check_home(shots: str | None = None) -> list[str]:
    """Home: the six setup steps from real state, Needs you, the status cards and Milo.

    Intent (INC-195, part home-setup): a new client shows 0 of 6 done and Needs you is empty;
    each step ticks only from published state and opens the page that finishes it; Needs you lists
    suggested answers waiting, a source that could not be read (only where sync results are kept),
    a failing test and a token close to expiry; a run of anything but the running version ticks
    Try it and says so; the list folds away at six of six; Milo is decoration with empty alt text.
    """
    from datetime import UTC, datetime, timedelta
    from unittest import mock

    from playwright.sync_api import sync_playwright

    from inbox_core.evals.judge import Verdict
    from inbox_core.examples.demo import EXAMPLE_DIR

    seen: list[str] = []

    def shot(page: Any, name: str) -> None:
        if shots:
            page.screenshot(path=f"{shots}/{name}.png", full_page=True)

    base = (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
    pages = {
        "identity": "assistant",
        "knowledge": "knowledge",
        "voice": "assistant",
        "who": "who",
        "try": "test",
        "live": "channels",
    }

    def alt_texts(inside: Any) -> list[str | None]:
        return [i.get_attribute("alt") for i in inside.locator("#view-home img").all()]

    with sync_playwright() as playwright, tempfile.TemporaryDirectory() as folder:
        fresh = base.replace("auto_answer = true\n", "")
        (Path(folder) / "fresh").mkdir()
        with running_home(Path(folder) / "fresh", fresh, mode="off") as (_stack, origin):
            browser, page, inside = open_console(playwright, origin, ADMIN_TOKEN)
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                inside.locator("#home-setup-list li").first.wait_for(timeout=15000)
                assert inside.locator("#view-home").is_visible()
                assert inside.locator("#home-setup-count").inner_text() == "0 of 6 done"
                assert home_steps(inside) == dict.fromkeys(pages, False)
                facts = [
                    row.locator(".muted").inner_text()
                    for row in inside.locator("#home-setup-list li").all()
                ]
                assert facts == [
                    "Your assistant has no name yet",
                    "No sources yet",
                    "Plain default voice",
                    "Every topic goes to a person",
                    "No tests yet",
                    "Every inbox is off",
                ], facts
                assert home_needs(inside) == []
                assert inside.locator("#home-needs-note").inner_text() == (
                    "Nothing needs you right now."
                )
                shot(page, "h1-new-client")
                seen.append(
                    "a new client's Home shows 0 of 6 done, one fact each, and Needs you empty"
                )

                alts = alt_texts(inside)
                assert len(alts) >= 2, alts
                assert set(alts) == {""}, alts
                loaded = inside.locator("#view-home img").evaluate_all(
                    "images => images.map((i) => i.complete && i.naturalWidth > 0)"
                )
                assert all(loaded), loaded
                setup = inside.locator("#milo-setup").get_attribute("src")
                needs = inside.locator("#milo-needs").get_attribute("src")
                assert setup == "/tab/assets/milo-wave.png", setup
                assert needs == "/tab/assets/milo-clipboard.png", needs
                seen.append("Milo's pictures load and every one has empty alt text beside words")

                for key, view in pages.items():
                    reopen_home(inside)
                    inside.locator(f'#home-setup-list [data-step="{key}"] button').click()
                    inside.locator(f"#view-{view}").wait_for(state="visible", timeout=15000)
                seen.append("each step's Open button shows the page that finishes it")

                assert errors == [], errors
            except BaseException:
                if shots:
                    page.screenshot(path=f"{shots}/failure.png", full_page=True)
                raise
            finally:
                browser.close()

        due = datetime.now(UTC).date() + timedelta(days=10)
        soon = due.isoformat()
        nice = f"{due.day} {due:%b %Y}"
        kept = {
            "version": 1,
            "at": "2027-01-03T09:00:00+00:00",
            "result": "failed",
            "detail": "",
            "sources": [{"id": "site", "type": "website", "entries": 0, "refused": 0}],
            "token_expires": {"posts": soon},
        }
        named = base + '\n[agent]\nname = "Mabel"\n' + KNOWLEDGE_SOURCES
        ladder = "Can I reserve the ladder for Saturday?"

        def accepts(**_kwargs: Any) -> Verdict:
            return Verdict(True, {}, (), "")

        (Path(folder) / "set").mkdir()
        with (
            mock.patch("inbox_core.chatwoot.app.judge_for", return_value=accepts),
            running_home(Path(folder) / "set", named, status=kept, golden=True, waiting=2) as (
                _stack,
                origin,
            ),
        ):
            browser, page, inside = open_console(playwright, origin, ADMIN_TOKEN)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                inside.locator("#home-setup-list li").first.wait_for(timeout=15000)
                assert home_steps(inside) == {
                    "identity": True,
                    "knowledge": True,
                    "voice": False,
                    "who": True,
                    "try": False,
                    "live": True,
                }, home_steps(inside)
                assert inside.locator("#home-setup-count").inner_text() == "4 of 6 done"
                needs = home_needs(inside)
                assert needs == [
                    "2 suggested answers waiting for you",
                    "Website · https://www.example.org could not be read",
                    f"The access token for Instagram account · 17841400000000000 expires {nice}",
                ], needs
                assert inside.locator("#milo-needs").get_attribute("src") == (
                    "/tab/assets/milo-thinking.png"
                )
                shot(page, "h3-needs-you")
                seen.append(
                    "four steps tick from the client's file and inboxes; Needs you lists the "
                    "waiting suggestions, the unreadable source and the token close to expiry"
                )

                inside.locator('#home-needs-list [data-need="suggestions"] button').click()
                inside.locator("#view-knowledge").wait_for(state="visible", timeout=15000)
                reopen_home(inside)
                inside.locator('#home-needs-list [data-need="source-site"] button').click()
                inside.locator("#view-knowledge").wait_for(state="visible", timeout=15000)
                seen.append("a Needs you row opens the page that finishes it")

                inside.locator('[data-view="assistant"]').click()
                tone = inside.locator("#view-assistant [data-slot=tone] textarea").first
                tone.wait_for(timeout=15000)
                tone.fill("Friendly and plain, short sentences.")
                reopen_home(inside)
                assert home_steps(inside)["voice"] is False
                seen.append("a tone typed but not published does not tick Choose how it speaks")

                inside.locator("#settings-bar button", has_text="Check").first.click()
                inside.locator("#settings-report", has_text="The code checks pass").wait_for(
                    timeout=15000
                )
                inside.locator("#settings-bar button.primary").click()
                inside.locator("#status.ok", has_text="Version 2").wait_for(timeout=30000)
                reopen_home(inside)
                assert home_steps(inside)["voice"] is True
                assert inside.locator("#home-setup-count").inner_text() == "5 of 6 done"
                seen.append("publishing the tone ticks Choose how it speaks: 5 of 6 done")

                inside.locator('[data-view="test"]').click()
                inside.locator("#tests-add").wait_for(timeout=15000)
                inside.locator("#tests-add").click()
                form = inside.locator("#test-form")
                form.get_by_label("A message a visitor might send").fill(ladder)
                form.get_by_label("It should go to the topic").select_option(label="Faq")
                form.get_by_label("Who should answer").select_option(label="The assistant")
                form.get_by_label("The answer must mention").fill("Wednesdays")
                form.get_by_role("button", name="Add the test").click()
                inside.locator("#tests-run").click()
                inside.locator("#tests-last", has_text="Last run").wait_for(timeout=90000)
                reopen_home(inside)
                assert home_steps(inside)["try"] is True
                needs = home_needs(inside)
                assert "2 tests failed in the last run, not of the version running now" in needs, (
                    needs
                )
                tried = (
                    inside.locator('#home-setup-list [data-step="try"] .muted').text_content() or ""
                )
                assert tried.endswith("(not a run of the version running now)"), tried
                assert inside.locator("#home-setup-count").inner_text() == (
                    "All six steps are done."
                )
                assert inside.locator("#home-setup-title").inner_text() == "Setup is done"
                folded = inside.locator("#home-setup-steps").evaluate("node => node.open")
                assert folded is False
                assert inside.locator("#milo-setup").get_attribute("src") == (
                    "/tab/assets/milo-face.png"
                )
                shot(page, "h4-folded")
                inside.locator("#home-setup-steps summary").click()
                assert inside.locator("#home-setup-list li").first.is_visible()
                seen.append(
                    "a test run ticks Try it, lists the failing test, and at 6 of 6 the list folds"
                )
                last7 = inside.locator("#overview-week").text_content() or ""
                assert "Messages" in last7, last7
                assert "Handed off" in last7, last7
                seen.append("Last 7 days keeps its figures")
                assert errors == [], errors
            except BaseException:
                if shots:
                    page.screenshot(path=f"{shots}/failure.png", full_page=True)
                raise
            finally:
                browser.close()
    return seen


def check_answers_editor(shots: str | None = None) -> list[str]:
    """Write, edit, restore and export approved answers on the Knowledge page.

    Intent (INC-195, part answers-editor): each answer shows its question and its own text; an
    administrator writes and rewrites answers in the console; a refused save shows the rule's own
    sentence and keeps what was typed; earlier versions can be restored and exported; none of it
    counts in the publish bar.
    """
    from playwright.sync_api import sync_playwright

    seen: list[str] = []

    def shot(page: Any, name: str) -> None:
        if shots:
            page.screenshot(path=f"{shots}/{name}.png", full_page=True)

    with (
        sync_playwright() as playwright,
        tempfile.TemporaryDirectory() as folder,
        running(Path(folder)) as (_stack, origin),
    ):
        browser, page, inside = open_console(playwright, origin, ADMIN_TOKEN)
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        same = {"Origin": origin}
        signed = httpx.post(
            f"{origin}/tab/session", json={"chatwoot_token": ADMIN_TOKEN}, headers=same
        )
        session = {"Authorization": f"Bearer {signed.json()['session_token']}", **same}
        answers = f"{origin}/tab/assistant/answers"
        try:
            inside.locator('[data-view="knowledge"]').wait_for(timeout=15000)
            inside.locator('[data-view="knowledge"]').click()
            inside.locator("#answers").wait_for(state="visible", timeout=15000)
            assert "approved or wrote" in inside.locator("#answers-title").inner_text()
            card = inside.locator("#answers")
            assert "save at once and are live in seconds" in card.inner_text()
            assert "do not count in the publish bar" in card.inner_text()
            seen.append("the card says its changes save at once, outside the publish bar")

            # Write an answer: question, answer, keywords and a last day.
            inside.locator("#answer-write").click()
            form = inside.locator("#answer-write-slot form")
            form.locator('[data-input="title"]').fill("Can I pay by card?")
            form.locator('[data-input="answer"]').fill(
                "Yes, we take <b>cards</b> at the counter.\nso do coins."
            )
            form.locator('[data-input="keywords"]').fill("card, pay")
            form.locator('[data-input="expires"]').fill("2099-12-31")
            form.locator('[data-action="save"]').click()
            row = inside.locator("#answers-list .answer", has_text="Can I pay by card?")
            row.wait_for(timeout=15000)
            assert inside.locator("#answer-write-slot form").count() == 0
            assert row.locator('[data-field="title"]').inner_text() == "Can I pay by card?"
            got = row.locator('[data-field="text"]').inner_text()
            assert got == "Yes, we take <b>cards</b> at the counter.\nso do coins.", repr(got)
            assert row.locator('[data-field="text"] b').count() == 0
            assert "Written by hand, last saved " in row.inner_text()
            assert "Used until 2099-12-31" in row.inner_text()
            kept = httpx.get(answers, headers=session).json()["answers"]
            assert [(a["title"], a["keywords"], a["expires_on"]) for a in kept] == [
                ("Can I pay by card?", ["card", "pay"], "2099-12-31")
            ], kept
            assert inside.locator("#settings-count").inner_text() == "Nothing changed"
            shot(page, "answers-1-written")
            seen.append(
                "a written answer shows question and text, is saved in the service, "
                "and the publish bar stays at Nothing changed"
            )

            # A refused save shows the rule's sentence and keeps what was typed.
            inside.locator("#answer-write").click()
            form = inside.locator("#answer-write-slot form")
            form.locator('[data-input="title"]').fill("opening  hours")
            form.locator('[data-input="answer"]').fill("We open at nine.")
            form.locator('[data-input="keywords"]').fill("hours")
            form.locator('[data-action="save"]').click()
            form.locator('[data-field="error"]').wait_for(state="visible", timeout=15000)
            sentence = form.locator('[data-field="error"]').inner_text()
            assert "hand-written answer already has this title" in sentence, sentence
            assert form.locator('[data-input="title"]').input_value() == "opening  hours"
            assert form.locator('[data-input="answer"]').input_value() == "We open at nine."
            assert form.locator('[data-input="keywords"]').input_value() == "hours"
            assert len(httpx.get(answers, headers=session).json()["answers"]) == 1
            shot(page, "answers-2-refused")
            seen.append(f"a refused save keeps the form and its typed text and says: {sentence}")
            form.locator('[data-action="cancel-form"]').click()
            assert inside.locator("#answer-write-slot form").count() == 0

            # Edit rewrites it; the form starts with the saved text.
            row.locator('[data-action="edit"]').click()
            edit = row.locator("form")
            assert row.locator('[data-action="edit"]').is_hidden()
            # A reload of the list (another answer saved) keeps the open form and what was typed.
            edit.locator('[data-input="title"]').fill("Can I pay by card here?")
            inside.locator("#answer-write").click()
            other = inside.locator("#answer-write-slot form")
            assert inside.locator("#answer-write").is_hidden()
            other.locator('[data-input="title"]').fill("Is there a lift?")
            other.locator('[data-input="answer"]').fill("yes, at the side door.")
            other.locator('[data-input="keywords"]').fill("lift")
            other.locator('[data-action="save"]').click()
            inside.locator("#answers-list .answer", has_text="Is there a lift?").wait_for(
                timeout=15000
            )
            assert edit.locator('[data-input="title"]').input_value() == "Can I pay by card here?"
            assert row.locator('[data-action="edit"]').is_hidden()
            # A request that never gets an answer says so in the form and frees Save.
            page.route("**/edit", lambda route: route.abort())
            edit.locator('[data-action="save"]').click()
            edit.locator('[data-field="error"]').wait_for(state="visible", timeout=15000)
            assert "Could not reach inbox-core" in edit.locator('[data-field="error"]').inner_text()
            assert edit.locator('[data-action="save"]').is_enabled()
            assert edit.locator('[data-input="title"]').input_value() == "Can I pay by card here?"
            page.unroute("**/edit")
            seen.append(
                "an open Edit form keeps its typed text when the list reloads, and an "
                "unreachable service shows a sentence and frees Save"
            )
            edit.locator('[data-input="title"]').fill("Can I pay by card?")
            assert edit.locator('[data-input="answer"]').input_value().startswith("Yes, we take")
            assert edit.locator('[data-input="expires"]').input_value() == "2099-12-31"
            edit.locator('[data-input="answer"]').fill("Yes, cards and coins at the counter.")
            edit.locator('[data-input="expires"]').fill("")
            edit.locator('[data-action="save"]').click()
            inside.locator(
                '#answers-list [data-field="text"]', has_text="cards and coins at the counter"
            ).wait_for(timeout=15000)
            kept = httpx.get(answers, headers=session).json()["answers"]
            card = next(a for a in kept if a["title"] == "Can I pay by card?")
            assert card["answer"] == "Yes, cards and coins at the counter.", kept
            assert card["expires_on"] is None
            assert "Used until" not in inside.locator("#answers-list").inner_text()
            assert "<b>" not in inside.locator("#answers-list").inner_text()
            seen.append(
                "Edit rewrites the answer and clears its last day; the list shows the new text"
            )

            # Earlier versions: export and Restore use the version before the last edit.
            inside.locator("#answers-versions summary").click()
            versions = inside.locator("#answers-versions-list li[data-version]")
            versions.nth(1).wait_for(timeout=15000)
            numbers = [int(v) for v in versions.evaluate_all("n => n.map(x => x.dataset.version)")]
            assert numbers == sorted(numbers, reverse=True), numbers
            assert len(numbers) >= 2, numbers
            assert "(now)" in versions.first.inner_text()
            assert versions.first.get_by_role("button", name="Restore").count() == 0
            listed = inside.locator("#answers-versions-list").inner_text()
            assert "chatwoot-user" not in listed, listed
            assert not re.search(r"approved-\d", listed), listed
            assert 'Edited "Can I pay by card?"' in listed, listed
            assert "Added by hand" in listed, listed
            seen.append("the versions list names answers by title and shows no saver or answer id")
            shot(page, "answers-3-versions")
            with page.expect_download() as download:
                versions.nth(1).get_by_role("button", name="Download file").click()
            saved = download.value
            text = Path(saved.path()).read_text(encoding="utf-8")
            assert saved.suggested_filename == f"approved-answers-v{numbers[1]}.md"
            assert "Can I pay by card?" in text, text
            assert "Yes, we take <b>cards</b> at the counter." in text, text
            seen.append(
                f"the export of version {numbers[1]} downloads as {saved.suggested_filename}"
            )

            # Restore asks first; Cancel changes nothing, confirming saves a new version.
            older = inside.locator(f'#answers-versions-list li[data-version="{numbers[1]}"]')
            older.get_by_role("button", name="Restore").click()
            older.get_by_role("button", name="Cancel").click()
            assert len(httpx.get(f"{answers}/versions", headers=session).json()["versions"]) == len(
                numbers
            )
            older.get_by_role("button", name="Restore").click()
            older.locator("button.danger").click()
            inside.locator(
                '#answers-list [data-field="text"]', has_text="Yes, we take <b>cards</b>"
            ).wait_for(timeout=15000)
            after = httpx.get(f"{answers}/versions", headers=session).json()["versions"]
            assert len(after) == len(numbers) + 1, after
            inside.locator(
                f'#answers-versions-list li[data-version="{numbers[0] + 1}"]', has_text="(now)"
            ).wait_for(timeout=15000)
            assert inside.locator("#settings-count").inner_text() == "Nothing changed"
            shot(page, "answers-4-restored")
            seen.append(
                f"Restore asks first, then brings version {numbers[1]} back as a new version"
            )

            # An answer another administrator removed: Edit's save shows the refusal.
            first = inside.locator("#answers-list .answer").first
            gone_id = first.get_attribute("data-answer")
            first.locator('[data-action="edit"]').click()
            assert httpx.post(f"{answers}/{gone_id}/remove", headers=session).status_code == 200
            edit = inside.locator("#answers-list .answer").first.locator("form")
            edit.locator('[data-action="save"]').click()
            inside.locator("#status.error").wait_for(timeout=15000)
            assert "no such answer" in inside.locator("#status").inner_text()
            seen.append("editing an answer that was removed meanwhile shows the refusal")
            inside.locator(
                "#answers-versions-list", has_text="Removed an answer no longer listed"
            ).wait_for(timeout=15000)
            seen.append("a removed answer reads as an answer no longer listed in the versions list")
            assert errors == [], errors
        except Exception:
            if shots:
                page.screenshot(path=f"{shots}/failure.png")
            raise
        finally:
            browser.close()
    return seen


class RouteSteps:
    """A step broker that knows two teams, an agent and one rule, and makes rules on request."""

    def __init__(self) -> None:
        self.made: list[tuple[str, str, str | None]] = []
        self.rules: dict[str, dict[str, Any]] = {
            "route-topic-reservation": {"kind": "team", "id": 4, "name": "Repairs", "rules": 1},
            "route-topic-faq": {"kind": "team", "id": 3, "name": "Front desk", "rules": 1},
        }

    def routes(self) -> dict[str, Any]:
        return {
            "routes": self.rules,
            "teams": [{"id": 3, "name": "Front desk"}, {"id": 4, "name": "Repairs"}],
            "agents": [{"id": 21, "name": "Ada Okafor"}],
            "automation_path": "/app/accounts/1/settings/automation/list",
        }

    def run(self, steps: Any) -> None:
        for step in steps:
            self.made.append((step.label, step.name, step.assignee_kind))
            self.rules[step.label] = {"kind": "team", "id": 3, "name": step.name, "rules": 1}

    def view(self) -> dict[str, Any]:
        return {"bot": {"name": "Helper"}, "inboxes": [], "secrets": []}

    def secrets(self) -> dict[str, str]:
        return {}


@contextmanager
def running_who(tmp_path: Path, steps: RouteSteps) -> Iterator[tuple[Stack, str]]:
    """The service with a step broker that has routes, and the example library's topics."""
    port = free_port()
    origin = f"http://127.0.0.1:{port}"
    stack = build_stack(
        tmp_path, host_steps=steps, chatwoot_origin=CHATWOOT_ORIGIN, public_origin=origin
    )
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


def check_goes_to(shots: str | None = None) -> list[str]:
    """Who answers, Goes to: a row's team read from Chatwoot's rules, and Add a rule.

    Intent (INC-216): each row a person answers or sends shows the team or agent that Chatwoot's
    automation rules assign its hand-offs to, as a link to Chatwoot's Automation page, or Add a
    rule, which asks for a name and makes one Chatwoot rule; the console stores no team.
    """
    from playwright.sync_api import sync_playwright

    seen: list[str] = []
    steps = RouteSteps()
    with (
        sync_playwright() as playwright,
        tempfile.TemporaryDirectory() as folder,
        running_who(Path(folder), steps) as (_stack, origin),
    ):
        browser, page, inside = open_console(playwright, origin, ADMIN_TOKEN)
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            inside.locator('[data-view="who"]').wait_for(timeout=15000)
            inside.locator('[data-view="who"]').click()
            reservation = inside.locator("#view-who tr.topic-row", has_text="Reservation")
            link = reservation.locator("td").nth(2).locator("a")
            link.wait_for(timeout=15000)
            assert link.inner_text() == "Repairs"
            assert link.get_attribute("href") == (
                f"{CHATWOOT_ORIGIN}/app/accounts/1/settings/automation/list"
            )
            assert link.get_attribute("target") == "_blank"
            assert "(team)" in reservation.locator("td").nth(2).inner_text()
            seen.append("a row with a rule shows its team as a link to Chatwoot's Automation page")

            damage = inside.locator("#view-who tr.topic-row", has_text="Damage report")
            assert damage.locator("td").nth(2).locator("input[type=text]").count() == 1
            faq = inside.locator("#view-who tr.topic-row", has_text="Faq").locator("td").nth(2)
            # The assistant answers this topic, yet a rule on its label still assigns the hand-offs
            # it sends (no answer, another language), so the rule is shown, not hidden.
            assert faq.locator("a").inner_text() == "Front desk", faq.inner_text()
            automated = inside.locator("#view-who tr.topic-row", has_text="Automated")
            assert automated.locator("td").nth(2).inner_text() == "Nobody: skipped"
            seen.append(
                "a row with no rule asks for a team or agent; a row the assistant answers"
                " still shows the rule that exists on it; a skipped row says nobody"
            )

            box = damage.locator("td").nth(2).locator("input[type=text]")
            box.fill("Front desk (team)")
            damage.locator("td").nth(2).get_by_role("button", name="Add a rule").click()
            damage.locator("td").nth(2).locator("a", has_text="Front desk").wait_for(timeout=15000)
            assert steps.made == [("route-topic-damage_report", "Front desk", "team")], steps.made
            seen.append("Add a rule sent the label and name to the host and the row now shows it")

            money = inside.locator("#view-who tr.rule-row", has_text="Refunds").locator("td").nth(2)
            assert money.locator("input[type=text]").count() == 1
            note = inside.locator("#view-who .note-row").inner_text()
            assert "Goes to is read from Chatwoot's automation rules" in note, note
            # A draft is not touched by any of it.
            assert inside.locator("#settings-count").inner_text() == "Nothing changed"
            seen.append("nothing in the draft changed: the rule is Chatwoot's")
            shot_path = f"{shots}/goes-to.png" if shots else None
            if shot_path:
                page.screenshot(path=shot_path, full_page=True)
            assert not errors, errors
        except Exception:
            if shots:
                page.screenshot(path=f"{shots}/failure.png")
            raise
        finally:
            browser.close()
    return seen


def check_legacy_who() -> list[str]:
    """A client saved with a retired approval list sees those topics as A person on Who answers.

    Intent (INC-219): no existing client sends more. The example's own sorting tests expect those
    topics answered, so this journey starts a client with none.
    """
    from playwright.sync_api import sync_playwright

    seen: list[str] = []
    held = (("[delivery]\n", '[delivery]\napproval_categories = ["faq", "membership"]\n'),)
    with sync_playwright() as playwright, tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "admin").mkdir()
        with running_quick(root / "admin", golden=False, replace=held) as (_stack, origin):
            browser, _page, inside = open_console(playwright, origin, ADMIN_TOKEN)
            try:
                inside.locator("#view-home").wait_for(state="visible", timeout=15000)
                inside.locator('[data-view="who"]').click()
                inside.locator("#view-who tr.topic-row").first.wait_for(timeout=15000)
                for name in ("Faq", "Membership"):
                    choice = inside.locator(f'#view-who select[aria-label="Who answers {name}"]')
                    assert choice.input_value() == "person", (name, choice.input_value())
                retired = inside.locator("body").evaluate(
                    """(_) => window.InboxDraft.get(["delivery", "approval_categories"])"""
                )
                assert retired is None, retired
                seen.append(
                    "topics saved as held for approval load as A person, with no retired key"
                )
            finally:
                browser.close()
    return seen


def check_file_answers(shots: str | None = None) -> list[str]:
    """An administrator edits and removes an answer of the organisation's file in a browser.

    Intent (INC-195, part file-answers): the file's answers are listed with their question and
    text and "From your organisation's file"; Edit saves the console's version, used at once in the
    file's place and marked "edited here" with the date; Remove hides it; "Use the file's version"
    drops the console's version; the file is never written; none counts in the publish bar.
    """
    from playwright.sync_api import sync_playwright

    seen: list[str] = []

    def shot(page: Any, name: str) -> None:
        if shots:
            page.screenshot(path=f"{shots}/{name}.png", full_page=True)

    with (
        sync_playwright() as playwright,
        tempfile.TemporaryDirectory() as folder,
        running_quick(Path(folder)) as (_stack, origin),
    ):
        browser, page, inside = open_console(playwright, origin, ADMIN_TOKEN)
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        same = {"Origin": origin}
        signed = httpx.post(
            f"{origin}/tab/session", json={"chatwoot_token": ADMIN_TOKEN}, headers=same
        )
        session = {"Authorization": f"Bearer {signed.json()['session_token']}", **same}
        answers = f"{origin}/tab/assistant/answers"
        try:
            inside.locator('[data-view="knowledge"]').wait_for(timeout=15000)
            inside.locator('[data-view="knowledge"]').click()
            inside.locator("#answers-file-list .answer").first.wait_for(timeout=15000)
            row = inside.locator('#answers-file-list [data-answer="TL-01"]')
            assert "From your organisation's file" in row.inner_text()
            assert row.locator('[data-field="text"]').inner_text().strip() != ""
            assert row.locator('[data-action="edit"]').is_visible()
            assert row.locator('[data-action="remove"]').is_visible()
            assert row.locator('[data-action="use-file"]').is_hidden()
            shot(page, "file-1-listed")
            seen.append("a file answer shows its question, its text and where it comes from")

            # Edit: the console's version is used at once, with who and when.
            row.locator('[data-action="edit"]').click()
            form = row.locator("form")
            assert form.locator('[data-input="title"]').input_value() == "Opening hours"
            form.locator('[data-input="answer"]').fill("We open Tuesday to Saturday, nine to five.")
            form.locator('[data-action="save"]').click()
            row.locator("text=edited here").wait_for(timeout=15000)
            assert "edited here " in row.inner_text()
            assert "nine to five" in row.locator('[data-field="text"]').inner_text()
            assert row.locator('[data-action="use-file"]').is_visible()
            listed = httpx.get(answers, headers=session).json()
            [mine] = [a for a in listed["file_answers"] if a["state"] == "edited"]
            assert mine["answer"].endswith("nine to five.")
            assert mine["edited_by"]
            assert inside.locator("#settings-count").inner_text() == "Nothing changed"
            shot(page, "file-2-edited")
            seen.append(
                "Edit saves the console's version, marked edited here, outside the publish bar"
            )

            # The button that names the edited entry still finds it, so visitors keep seeing it.
            inside.locator('[data-view="assistant"]').click()
            inside.locator("[data-outline] > li").first.wait_for(timeout=15000)
            inside.locator("[data-row=hours] .qr-row__title").click()
            editor = inside.locator("[data-editor=hours]")
            editor.wait_for(timeout=15000)
            assert editor.locator("[data-entry-select]").input_value() == "TL-01"
            assert inside.locator('[data-entry-state="missing"]').count() == 0
            shot(page, "file-2b-button-on-edited-entry")
            seen.append("a quick-reply button on the edited entry still finds it")
            inside.locator('[data-view="knowledge"]').click()
            row = inside.locator('#answers-file-list [data-answer="TL-01"]')

            # A refused edit shows the rule and keeps what was typed.
            row.locator('[data-action="edit"]').click()
            form = row.locator("form")
            form.locator('[data-input="answer"]').fill("Write to desk@example.org for row.")
            form.locator('[data-action="save"]').click()
            form.locator('[data-field="error"]').wait_for(state="visible", timeout=15000)
            assert form.locator('[data-input="answer"]').input_value().startswith("Write to desk")
            form.locator('[data-action="cancel-form"]').click()
            seen.append("a refused edit shows the rule's sentence and keeps what was typed")

            # Use the file's version drops the console's version.
            row.locator('[data-action="use-file"]').click()
            row.locator("text=edited here").wait_for(state="detached", timeout=15000)
            back = httpx.get(answers, headers=session).json()
            assert {a["state"] for a in back["file_answers"]} == {"file"}
            seen.append("Use the file's version drops the console's version")

            # Remove asks first, then hides the file's entry.
            row = inside.locator('#answers-file-list [data-answer="TL-01"]')
            row.locator('[data-action="remove"]').click()
            assert "file itself is not changed" in row.inner_text()
            row.locator('[data-action="confirm"]').click()
            inside.locator("#answers-file-list .answer", has_text="removed here").wait_for(
                timeout=15000
            )
            gone = httpx.get(answers, headers=session).json()
            assert [a["state"] for a in gone["file_answers"] if a["id"] == "TL-01"] == ["removed"]
            shot(page, "file-3-removed")
            seen.append("Remove asks first and hides the file's entry, which can be brought back")
            assert errors == [], errors
        except Exception:
            if shots:
                page.screenshot(path=f"{shots}/failure.png")
            raise
        finally:
            browser.close()
    return seen


def main() -> int:
    shots = os.environ.get("BROWSER_CONSOLE_SHOTS")
    for line in [
        *check_console(shots),
        *check_quick_reply_editor(shots),
        *check_pages(shots),
        *check_legacy_who(),
        *check_assistant_page(shots),
        *check_knowledge_page(shots),
        *check_test_page(shots),
        *check_test_run(shots),
        *check_answers_editor(shots),
        *check_file_answers(shots),
        *check_channels(shots),
        *check_home(shots),
        *check_goes_to(shots),
    ]:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
