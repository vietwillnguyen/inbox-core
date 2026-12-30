"""The nightly knowledge sync's read of the console's sources, through the bundle's proxy.

demo.sh makes a read key beside the tab secret, keeps it in ``.local/secrets.env``
and gives it to the service, so the bot host answers the address ``urls``
prints for the client's repository to that key alone, with the running settings
version's sources (docs/knowledge-sync.md, "How the sync gets the list").
"""

from __future__ import annotations

from typing import Any

import httpx

from tests.demo_e2e.bundle import read_env

ADDRESS = "/tab/sync/knowledge-sources"


def sync_read(bundle: dict[str, str], key: str | None) -> httpx.Response:
    """What the bot host answers the sync's request sent with ``key`` (none: no header)."""
    headers = {} if key is None else {"Authorization": f"Bearer {key}"}
    return httpx.get(f"{bundle['BOT_ORIGIN']}{ADDRESS}", headers=headers, timeout=20)


def live_settings(bundle: dict[str, str], session: str) -> dict[str, Any]:
    """The running settings version, as the console's administrator reads it."""
    response = httpx.get(
        f"{bundle['BOT_ORIGIN']}/tab/assistant/settings",
        headers={"Origin": bundle["BOT_ORIGIN"], "Authorization": f"Bearer {session}"},
        timeout=20,
    )
    assert response.status_code == 200, response.text
    live: dict[str, Any] = response.json()
    return live


def test_the_sync_reads_the_running_versions_sources_with_the_bundles_read_key(
    bundle: dict[str, str], tab_session: str
) -> None:
    key = read_env("secrets.env")["INBOX_CORE_SYNC_READ_KEY"]
    assert len(key) >= 32
    assert key != read_env("secrets.env")["INBOX_CORE_TAB_SECRET"]

    response = sync_read(bundle, key)

    assert response.status_code == 200, response.text
    live = live_settings(bundle, tab_session)
    assert response.json() == {
        "version": live["version"],
        "sources": live["settings"].get("knowledge", {}).get("sources", []),
    }


def test_the_sources_are_refused_without_the_read_key(
    bundle: dict[str, str], tab_session: str
) -> None:
    for key in (None, "not-the-read-key-of-this-bundle-at-all-0000", tab_session):
        response = sync_read(bundle, key)
        assert response.status_code == 401, response.text
        assert "sources" not in response.text
