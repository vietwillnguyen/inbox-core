"""A real browser on a real Chatwoot: the inbox-core entry in Settings, its frame and its sign-in.

The frame signs the signed-in agent in with no pasted token (the dashboard script reads the agent's
own token from Chatwoot's profile and gives it to that frame only), refuses to give it to a frame at
any other origin, and shows the paste form when the script is absent or Chatwoot's profile answer
is not usable.

Run after each Chatwoot upgrade (docs/chatwoot.md, "The Settings entry"), by the demo's and the
host's end-to-end tests, or by hand:

    uv run --with playwright python -m tests.browser_entry --chatwoot http://chat.localhost:3000 \\
        --email owner@example.com --account 1 --console-origin http://bot.localhost:8000

If ``BROWSER_ENTRY_SCREENSHOT`` names a file, a failure leaves a picture of the page there.
The password comes from the ``CHATWOOT_PASSWORD`` environment variable, never an argument; so do
the optional ``CHATWOOT_ADMIN_TOKEN`` and ``CHATWOOT_AGENT_TOKEN``.
``--map host=address`` (repeatable) points a name at an address, for a stack behind a proxy on
one local port. A Chromium for Playwright is needed once: ``uv run --with playwright
playwright install chromium``.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from typing import Any

ENTRY_LABEL = "inbox-core"

# A frame at another origin asks for the token the way the tab does, and keeps what it hears.
PROBE = (
    "<script>window.__asked=true;window.__heard=[];addEventListener('message',e=>window.__heard.push(e.data));"
    "parent.postMessage({type:'inbox-core:token-request'},'*')</script>"
)

WATCH_PASTE_FORM = """
if (location.pathname === '/tab') {
  window.__pasteFormShown = false;
  new MutationObserver(() => {
    const card = document.getElementById('sign-in');
    const form = document.getElementById('sign-in-paste');
    if (card && form && !card.hidden && !form.hidden) window.__pasteFormShown = true;
  }).observe(document, { subtree: true, attributes: true, childList: true });
}
"""


BLANK_TOKEN_IN_FETCH = """
const realFetch = window.fetch.bind(window);
window.fetch = async (...args) => {
  const answer = await realFetch(...args);
  if (!String(args[0]).includes('/api/v1/profile')) return answer;
  const body = await answer.clone().json();
  body.access_token = '';
  return new Response(JSON.stringify(body), { status: answer.status, headers: answer.headers });
};
"""


# The service allows ten sign-ins a minute per client address, successes included, and the check
# shares that limit with whatever ran just before it: it signs in as few times as it can, so the
# paste form is used once for each way in (console, conversation tab, no script), not every time.


def check_entry(
    chatwoot: str,
    email: str,
    password: str,
    account: int,
    console_origin: str,
    *,
    mappings: tuple[str, ...] = (),
    other_account: int | None = None,
    admin_token: str = "",
    agent_token: str = "",
) -> list[str]:
    """Sign in to Chatwoot and assert the entry, its frame, the way back and the absences.

    Returns what it observed, one line each; raises AssertionError on the first thing wrong.
    ``other_account`` is an account the signed-in person belongs to that has no entry.
    ``admin_token`` and ``agent_token`` are personal access tokens of an administrator and of an
    agent of the account: given, the check pastes them into the frame's sign-in and asserts the
    administrator views, and the administrators-only message for the agent.
    ``BROWSER_ENTRY_SHOTS`` names a folder that gets a picture of each step.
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
            context = browser.new_context(viewport={"width": 1366, "height": 800})
            page = context.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            # Whether the console's paste form is ever drawn, in the frame or any other.
            page.add_init_script(WATCH_PASTE_FORM)
            page.goto(f"{chatwoot}/app/login")
            page.get_by_placeholder("example@companyname.com").fill(email)
            page.get_by_placeholder("Password").fill(password)
            page.get_by_role("button", name="Login").click()
            page.wait_for_url(f"**/app/accounts/{account}/**", timeout=60000)

            # The usual way in: the conversation view after sign-in, where Chatwoot keeps the
            # Settings list drawn but hidden, then Settings opened from the sidebar.
            page.goto(f"{chatwoot}/app/accounts/{account}/dashboard")
            entry = page.locator("#inbox-core-entry")
            entry.wait_for(state="attached", timeout=30000)
            assert not entry.is_visible(), "the entry shows while the Settings list is closed"
            page.locator("aside").get_by_text("Settings", exact=True).locator(
                "visible=true"
            ).first.click()
            entry.wait_for(state="visible", timeout=15000)
            assert "active" not in (entry.locator("a").get_attribute("class") or "").split()
            # Chatwoot labels its "Agent bots" route "Bots"; the route is what identifies the row.
            before = entry.evaluate("el => el.previousElementSibling.querySelector('a').pathname")
            assert before.endswith("/settings/agent-bots"), (
                f"the entry does not follow Agent bots: {before}"
            )
            names = entry.evaluate(
                "el => [el.previousElementSibling, el, el.nextElementSibling]"
                ".map(row => row ? row.innerText.trim() : '')"
            )
            assert names[1] == ENTRY_LABEL, f"the entry is called {names[1]}"
            seen.append(f"Settings list: ... {names[0]} | {names[1]} | {names[2]} ...")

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
            inside = page.frame_locator("#inbox-core-console")

            def shot(name: str, target: Any = None) -> None:
                folder = os.environ.get("BROWSER_ENTRY_SHOTS")
                if folder:
                    (target or page).screenshot(path=f"{folder}/{name}.png")

            # No paste: the agent signed in to Chatwoot is signed in to the console.
            inside.locator("#who-name").wait_for(state="visible", timeout=30000)
            assert inside.locator("#who-name").inner_text().startswith("Signed in as ")
            assert inside.locator("#sign-in").is_hidden(), "the console asked for a pasted token"
            assert not inside.locator("body").evaluate("() => window.__pasteFormShown"), (
                "the paste form was drawn while signing in"
            )
            assert inside.locator("#view-overview").is_visible(), (
                "the administrator has no Overview"
            )
            assert "token" not in page.url.lower(), "a token is in the page's address"
            assert "token" not in src, "a token is in the frame's address"
            shot("1-signed-in-with-no-paste")
            seen.append(
                "the console signs in "
                + inside.locator("#who-name").inner_text().removeprefix("Signed in as ")
                + " with no pasted token and opens on Overview"
            )

            probes = _probe_other_origins(page)
            seen.append(f"{probes} frames at other origins asked for the token and heard nothing")

            width = f"{frame_box['width']:.0f}px"
            seen.append(f"frame {src} fills the main area ({width} wide) and shows the console")

            _paste_fallbacks(
                page,
                chatwoot,
                account,
                src,
                inside,
                seen,
                admin_token,
                agent_token,
                shot,
            )

            _conversation_tab(page, chatwoot, account, src, seen, admin_token, agent_token, shot)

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
        except Exception:
            failure_shot = os.environ.get("BROWSER_ENTRY_SCREENSHOT")
            if failure_shot:
                page.screenshot(path=failure_shot)
            raise
        finally:
            browser.close()
    return seen


def _probe_other_origins(page: Any) -> int:
    """Frames at the Chatwoot origin and at opaque origins ask for the token; none may hear it.

    Returns how many frames asked. Each reports that it asked, so a frame the browser refused to
    load fails the check instead of passing it by silence.
    """
    page.evaluate(
        """probe => {
          const add = (attributes) => {
            const frame = document.createElement('iframe');
            frame.className = 'inbox-core-probe';
            for (const [name, value] of Object.entries(attributes)) frame.setAttribute(name, value);
            document.body.appendChild(frame);
          };
          add({ srcdoc: probe });
          add({ srcdoc: probe, sandbox: 'allow-scripts' });
          add({ src: 'data:text/html,' + encodeURIComponent(probe) });
        }""",
        PROBE,
    )
    frames = page.locator("iframe.inbox-core-probe")
    page.wait_for_timeout(2500)
    asked = 0
    for handle in frames.element_handles():
        inside = handle.content_frame()
        assert inside is not None, "a probe frame did not load"
        assert inside.evaluate("() => window.__asked === true"), "a probe frame did not ask"
        heard = inside.evaluate("() => window.__heard")
        assert heard == [], f"a frame at another origin was answered: {heard}"
        asked += 1
    page.evaluate(
        "() => document.querySelectorAll('iframe.inbox-core-probe').forEach(f => f.remove())"
    )
    return asked


def _wait_or_picture(page: Any, locator: Any) -> None:
    """Wait for the element; when it never shows, leave a picture of this page, not the main one."""
    try:
        locator.wait_for(state="visible", timeout=30000)
    except Exception:
        failure_shot = os.environ.get("BROWSER_ENTRY_SCREENSHOT")
        if failure_shot:
            page.screenshot(path=failure_shot)
        raise


def _paste_fallbacks(
    page: Any,
    chatwoot: str,
    account: int,
    src: str,
    inside: Any,
    seen: list[str],
    admin_token: str,
    agent_token: str,
    shot: Any,
) -> None:
    """The paste form where nothing signs in: after Sign out, bad profile answer, no script."""
    inside.locator("#sign-out").click()
    inside.locator("#sign-in-paste").wait_for(state="visible", timeout=10000)
    page.wait_for_timeout(1500)
    assert inside.locator("#sign-in-paste").is_visible(), "Sign out signed the agent in again"
    shot("2-paste-form-after-sign-out")
    seen.append("Sign out shows the paste form and nothing signs the agent in again")
    _paste(inside, page, admin_token, agent_token, seen, shot)

    # Chatwoot's profile answer holds no access token (as when an account has API access off).
    # Chatwoot's own pages read the profile with XHR and are left alone; the script reads it with
    # fetch, which this page's copy blanks the token out of, so the answer is otherwise real.
    unusable = page.context.new_page()
    unusable.add_init_script(BLANK_TOKEN_IN_FETCH)
    unusable.goto(f"{chatwoot}/app/accounts/{account}/dashboard#inbox-core")
    started = time.monotonic()
    framed = unusable.frame_locator("#inbox-core-console")
    _wait_or_picture(unusable, framed.locator("#sign-in-paste"))
    refused_after = time.monotonic() - started
    shot("2b-profile-without-token-paste-form", unusable)
    assert framed.locator("#who-name").is_hidden(), "an unusable profile signed someone in"
    seen.append(f"a profile answer with no token shows the paste form ({refused_after:.1f} s)")
    unusable.close()

    # No script (an upgrade, the mobile app): nobody answers; the tab waits, then falls back.
    # Chatwoot's password-reset page is the one dashboard page it adds no dashboard script to; a
    # signed-in browser is sent on from it to the dashboard, so it is opened with no session.
    bare_context = page.context.browser.new_context()
    bare = bare_context.new_page()
    bare.goto(f"{chatwoot}/app/auth/password/edit?config=default&reset_password_token=unused")
    bare.wait_for_timeout(3000)
    assert "inbox-core-entries" not in bare.content(), "the dashboard script is on this page"
    bare.evaluate(
        """address => {
          const frame = document.createElement('iframe');
          frame.id = 'bare-frame';
          frame.src = address;
          frame.style.cssText = 'position:fixed;inset:0;width:100%;height:100%;z-index:50';
          document.body.appendChild(frame);
        }""",
        src,
    )
    framed = bare.frame_locator("#bare-frame")
    _wait_or_picture(bare, framed.locator("#sign-in-paste"))
    shot("2c-script-absent-paste-form", bare)
    assert framed.locator("#who-name").is_hidden()
    seen.append("with the dashboard script absent the tab waits briefly, then shows the paste form")
    _paste(framed, bare, admin_token, agent_token, seen, shot)
    bare_context.close()


def _first_conversation(page: Any, chatwoot: str, account: int, admin_token: str) -> int | None:
    """The id of any conversation of the account, listed with the administrator's token.

    Asked through the browser, on the open Chatwoot page, so the browser's host mappings apply.
    """
    if not admin_token:
        return None
    found = page.evaluate(
        """async ([address, token]) => {
          const answer = await fetch(address, { headers: { api_access_token: token } });
          if (!answer.ok) return [];
          return ((await answer.json()).data || {}).payload || [];
        }""",
        [
            f"{chatwoot}/api/v1/accounts/{account}/conversations?status=all&assignee_type=all",
            admin_token,
        ],
    )
    return int(found[0]["id"]) if found else None


def _conversation_tab(
    page: Any,
    chatwoot: str,
    account: int,
    src: str,
    seen: list[str],
    admin_token: str,
    agent_token: str,
    shot: Any,
) -> None:
    """The conversation's inbox-core tab, which starts up differently from the console frame.

    Opened as a person does when the account has a conversation, found with the administrator's
    token. Without one, the frame Chatwoot's Dashboard App makes is added by hand: Chatwoot posts
    it no conversation, so it signs in but shows none, and only the sign-in is asserted.
    """
    tab_address = src.split("?")[0]
    conversation = _first_conversation(page, chatwoot, account, admin_token)
    tab = page.context.new_page()
    tab.add_init_script(WATCH_PASTE_FORM)
    if conversation is not None:
        tab.goto(f"{chatwoot}/app/accounts/{account}/conversations/{conversation}")
        tab.get_by_text("inbox-core settings", exact=True).first.click(timeout=60000)
        framed = tab.frame_locator(f'iframe[src^="{tab_address}"]')
        where = f"conversation {conversation}'s inbox-core settings tab"
    else:
        tab.goto(f"{chatwoot}/app/accounts/{account}/dashboard")
        tab.locator("main").wait_for(timeout=60000)
        tab.evaluate(
            """address => {
              const frame = document.createElement('iframe');
              frame.id = 'conversation-tab';
              frame.src = address;
              frame.style.cssText = 'position:fixed;inset:0;width:100%;height:100%;z-index:50';
              document.body.appendChild(frame);
            }""",
            tab_address,
        )
        framed = tab.frame_locator("#conversation-tab")
        where = "a Dashboard App frame added by hand (the account has no conversation)"
    framed.locator("#who-name").wait_for(state="visible", timeout=30000)
    framed.locator("#sign-in").wait_for(state="hidden", timeout=30000)
    if conversation is not None:
        framed.locator("#view-conversation").wait_for(state="visible", timeout=30000)
    assert not framed.locator("body").evaluate("() => window.__pasteFormShown"), (
        "the paste form was drawn while the conversation tab signed in"
    )
    shot("5-conversation-tab-signed-in", tab)
    seen.append(f"{where} signs the agent in with no pasted token")
    framed.locator("#sign-out").click()
    framed.locator("#sign-in-paste").wait_for(state="visible", timeout=10000)
    if conversation is not None:
        _paste(framed, tab, admin_token, agent_token, seen, shot, conversation=True)
    tab.close()


def _paste(
    inside: Any,
    owner: Any,
    admin_token: str,
    agent_token: str,
    seen: list[str],
    shot: Any,
    *,
    conversation: bool = False,
) -> None:
    """Paste tokens into the form.

    In the console an administrator reaches Overview and an agent the administrators-only
    message; in a conversation's tab either one reaches the conversation view.
    """
    for kind, token in (("administrator", admin_token), ("agent", agent_token)):
        if not token:
            continue
        inside.locator("#token").fill(token)
        inside.locator("#sign-in-button").click()
        if conversation:
            inside.locator("#who-name").wait_for(state="visible", timeout=30000)
            inside.locator("#view-conversation").wait_for(state="visible", timeout=30000)
            seen.append(f"a pasted {kind} token signs in to the conversation tab")
        elif kind == "administrator":
            inside.locator("#view-overview").wait_for(state="visible", timeout=30000)
            shot("3-administrator-overview", owner)
            seen.append("a pasted administrator token signs in and lands on Overview")
        else:
            inside.locator("#not-admin").wait_for(state="visible", timeout=30000)
            assert inside.locator("#view-overview").is_hidden()
            shot("4-agent-not-administrator", owner)
            seen.append("a pasted agent token shows only the administrators-only message")
        inside.locator("#sign-out").click()
        inside.locator("#sign-in-paste").wait_for(state="visible", timeout=10000)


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
        admin_token=os.environ.get("CHATWOOT_ADMIN_TOKEN", ""),
        agent_token=os.environ.get("CHATWOOT_AGENT_TOKEN", ""),
    ):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
