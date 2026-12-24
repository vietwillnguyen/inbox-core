"""The inbox-core entry in Chatwoot's Settings list, in a real browser.

The seed writes Chatwoot's DASHBOARD_SCRIPTS setting with the account's console address
(``seed_common.rb``, ``DashboardEntry``); the script adds the entry after Agent bots and a click
frames the console over the main area. Chatwoot's sidebar is not ours, so this runs after each
Chatwoot upgrade: ``tests/browser_entry.py`` says how to install the browser. Skipped without it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from tests.demo_e2e.bundle import rails, read_env

pytest.importorskip("playwright.sync_api")


def test_the_setting_holds_this_accounts_console_address(bundle: dict[str, str]) -> None:
    script = rails("print InstallationConfig.find_by(name: 'DASHBOARD_SCRIPTS').value")
    assert f"{bundle['BOT_ORIGIN']}/tab?console=1" in script
    assert json.dumps(bundle["CHATWOOT_ACCOUNT_ID"]) in script


def test_the_entry_and_its_frame_in_a_browser(bundle: dict[str, str]) -> None:
    people = read_env("people.env")
    result = subprocess.run(  # noqa: S603 - our own module, arguments from the bundle's files
        [
            sys.executable,
            "-m",
            "tests.browser_entry",
            "--chatwoot",
            bundle["CHAT_ORIGIN"],
            "--email",
            people["CHATWOOT_ADMIN_EMAIL"],
            "--account",
            bundle["CHATWOOT_ACCOUNT_ID"],
            "--console-origin",
            bundle["BOT_ORIGIN"],
        ],
        env={
            **os.environ,
            "CHATWOOT_PASSWORD": people["CHATWOOT_ADMIN_PASSWORD"],
            "CHATWOOT_ADMIN_TOKEN": bundle["CHATWOOT_ADMIN_TOKEN"],
            "CHATWOOT_AGENT_TOKEN": bundle.get("CHATWOOT_AGENT_TOKEN", ""),
        },
        capture_output=True,
        text=True,
        timeout=240,
    )
    assert result.returncode == 0, result.stdout + result.stderr
