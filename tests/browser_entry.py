"""A real browser on a real Chatwoot: the inbox-core settings entry and its frame.

Run after each Chatwoot upgrade (docs/chatwoot.md, "The Settings entry"), by the demo's and the
host's end-to-end tests, or by hand:

    uv run --with playwright python -m tests.browser_entry --chatwoot http://chat.localhost:3000 \\
        --email owner@example.com --account 1 --console-origin http://bot.localhost:8000

The password comes from the ``CHATWOOT_PASSWORD`` environment variable, never an argument.
``--map host=address`` (repeatable) points a name at an address, for a stack behind a proxy on
one local port. A Chromium for Playwright is needed once: ``uv run --with playwright
playwright install chromium``.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

ENTRY_LABEL = "inbox-core settings"


def check_entry(
    chatwoot: str,
    email: str,
    password: str,
    account: int,
    console_origin: str,
    *,
    mappings: tuple[str, ...] = (),
    other_account: int | None = None,
) -> list[str]:
    """Sign in to Chatwoot and assert the entry, its frame, the way back and the absences.

    Returns what it observed, one line each; raises AssertionError on the first thing wrong.
    ``other_account`` is an account the signed-in person belongs to that has no entry.
    """
    from playwright.sync_api import sync_playwright

    seen: list[str] = []
    args = (
        [f"--host-resolver-rules={','.join(f'MAP {m.replace("=", " ")}' for m in mappings)}"]
        if mappings
        else []
    )
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=args)
        try:
            page = browser.new_page(viewport={"width": 1366, "height": 800})
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"{chatwoot}/app/login")
            page.locator('input[type="email"]').fill(email)
            page.locator('input[type="password"]').fill(password)
            page.locator('button[type="submit"]').click()
            page.wait_for_url(f"**/app/accounts/{account}/**", timeout=60000)

            # The usual way in: the conversation view after sign-in, where Chatwoot keeps the
            # Settings list drawn but hidden, then Settings opened from the sidebar.
            page.goto(f"{chatwoot}/app/accounts/{account}/dashboard")
            entry = page.locator("#inbox-core-entry")
            entry.wait_for(state="attached", timeout=30000)
            assert not entry.is_visible(), "the entry shows while the Settings list is closed"
            page.locator("aside").get_by_text("Settings", exact=True).first.click()
            entry.wait_for(state="visible", timeout=15000)
            assert "active" not in (entry.locator("a").get_attribute("class") or "").split()
            labels = page.locator("aside li:has(a)").all_inner_texts()
            names = [text.strip() for text in labels]
            after = names.index("Agent bots") + 1
            assert names[after] == ENTRY_LABEL, f"the entry is not after Agent bots: {names}"
            seen.append(
                f"Settings list: ... {names[after - 1]} | {names[after]} | {names[after + 1]} ..."
            )

            entry.locator("a").click()
            frame_element = page.locator("main #inbox-core-console")
            frame_element.wait_for(timeout=10000)
            src = frame_element.get_attribute("src") or ""
            assert src.startswith(console_origin), f"the frame points at {src}"
            assert "console=1" in src, f"the frame points at {src}"
            assert page.url.endswith("#inbox-core"), page.url
            main_box = page.locator("main").bounding_box()
            frame_box = frame_element.bounding_box()
            assert main_box is not None, "no main area"
            assert frame_box is not None, "the frame has no box"
            assert abs(frame_box["x"] - main_box["x"]) < 2, "the frame starts beside the sidebar"
            assert abs(frame_box["width"] - main_box["width"]) < 2, "the frame fills the main area"
            heading = page.frame_locator("#inbox-core-console").locator("h1")
            heading.wait_for(timeout=15000)
            assert heading.inner_text() == "inbox-core"
            sign_in = page.frame_locator("#inbox-core-console").locator("#sign-in, #tabs")
            sign_in.first.wait_for(timeout=15000)
            width = f"{frame_box['width']:.0f}px"
            seen.append(f"frame {src} fills the main area ({width} wide) and shows the console")

            page.reload()
            page.locator("main #inbox-core-console").wait_for(timeout=30000)
            seen.append("after a reload, #inbox-core brings the frame back")

            page.locator('aside a[href$="/settings/macros"]').click()
            page.wait_for_selector("#inbox-core-console", state="detached", timeout=10000)
            seen.append("another Settings item closes the frame")

            if other_account is not None:
                page.goto(f"{chatwoot}/app/accounts/{other_account}/settings/agent-bots")
                page.locator('aside a[href$="/settings/agent-bots"]').wait_for(timeout=30000)
                page.wait_for_timeout(1000)
                assert page.locator("#inbox-core-entry").count() == 0, (
                    "an account without inbox-core has the entry"
                )
                seen.append(f"account {other_account} has no inbox-core and no entry")
            assert not errors, f"page errors: {errors}"
        finally:
            browser.close()
    return seen


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    parser.add_argument("--chatwoot", required=True)
    parser.add_argument("--email", required=True)
    parser.add_argument("--account", type=int, required=True)
    parser.add_argument("--console-origin", required=True)
    parser.add_argument("--map", action="append", default=[])
    parser.add_argument("--other-account", type=int)
    found: Any = parser.parse_args(argv)
    for line in check_entry(
        found.chatwoot,
        found.email,
        os.environ["CHATWOOT_PASSWORD"],
        found.account,
        found.console_origin,
        mappings=tuple(found.map),
        other_account=found.other_account,
    ):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
