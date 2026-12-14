"""The client's logo and name on the owner's dashboard, its sign-in page and the widget.

demo.sh serves the logo the client's page.toml names, or the one DEMO_LOGO
names instead, beside the visitor's page, and the seed sets Chatwoot's branding
to it and the organisation's name; without a logo Chatwoot's own comes back.
The bundled shop has none, so these tests give it one with DEMO_LOGO and seed
again without it when they finish.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.demo_e2e.bundle import demo

# A 1x1 PNG.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="
)
# What config/installation_config.yml ships for the keys the seed brands.
CHATWOOTS_OWN = {
    "INSTALLATION_NAME": "Chatwoot",
    "LOGO": "/brand-assets/logo.svg",
    "LOGO_DARK": "/brand-assets/logo_dark.svg",
    "LOGO_THUMBNAIL": "/brand-assets/logo_thumbnail.svg",
    "WIDGET_BRAND_URL": "https://www.chatwoot.com",
    "DISPLAY_MANIFEST": True,
}


def global_config(html: str) -> dict[str, Any]:
    """The ``window.globalConfig`` a Chatwoot page carries."""
    marker = "window.globalConfig = "
    config, _ = json.JSONDecoder().raw_decode(html, html.index(marker) + len(marker))
    found: dict[str, Any] = config
    return found


def sign_in_page(bundle: dict[str, str]) -> str:
    response = httpx.get(f"{bundle['CHAT_ORIGIN']}/app/login", timeout=30)
    response.raise_for_status()
    return response.text


def widget_page(bundle: dict[str, str]) -> str:
    response = httpx.get(
        f"{bundle['CHAT_ORIGIN']}/widget",
        params={"website_token": bundle["CHATWOOT_WEBSITE_TOKEN"]},
        timeout=30,
    )
    response.raise_for_status()
    return response.text


def organisation(bundle: dict[str, str]) -> str:
    response = httpx.get(
        f"{bundle['CHAT_ORIGIN']}/api/v1/accounts/{bundle['CHATWOOT_ACCOUNT_ID']}",
        headers={"api_access_token": bundle["CHATWOOT_ADMIN_TOKEN"]},
        timeout=20,
    )
    response.raise_for_status()
    name: str = response.json()["name"]
    return name


@pytest.fixture
def logo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The bundle seeded with a logo, then seeded again without one."""
    path = tmp_path / "mark.png"
    path.write_bytes(PNG)
    monkeypatch.setenv("DEMO_LOGO", str(path))
    demo("seed")
    yield path
    monkeypatch.delenv("DEMO_LOGO", raising=False)
    demo("seed")


def test_the_dashboard_and_the_widget_show_the_clients_logo_and_name(
    bundle: dict[str, str], logo: Path
) -> None:
    served = f"{bundle['PAGE_ORIGIN']}/logo.png"
    image = httpx.get(served, timeout=20)
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/png"
    assert image.content == logo.read_bytes()

    name = organisation(bundle)
    page = sign_in_page(bundle)
    config = global_config(page)
    assert config["INSTALLATION_NAME"] == name
    assert config["BRAND_NAME"] == name
    assert config["LOGO"] == config["LOGO_DARK"] == config["LOGO_THUMBNAIL"] == served
    # The bundled shop's page.toml names no website: "Powered by" leads to its page.
    assert config["WIDGET_BRAND_URL"] == bundle["PAGE_ORIGIN"]
    assert config["DISPLAY_MANIFEST"] is False
    # The tab's title and icon, and none of Chatwoot's own icons beside it.
    assert f"<title>\n      {name}\n    </title>" in page
    assert f'<link rel="icon" type="image/png" sizes="512x512" href="{served}">' in page
    assert "favicon-32x32.png" not in page

    widget = global_config(widget_page(bundle))
    assert widget["LOGO_THUMBNAIL"] == served
    assert widget["INSTALLATION_NAME"] == name
    assert widget["WIDGET_BRAND_URL"] == bundle["PAGE_ORIGIN"]


def test_without_a_logo_chatwoot_shows_its_own_again(
    bundle: dict[str, str], logo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert global_config(sign_in_page(bundle))["INSTALLATION_NAME"] != "Chatwoot"
    monkeypatch.delenv("DEMO_LOGO")
    demo("seed")
    config = global_config(sign_in_page(bundle))
    assert {key: config[key] for key in CHATWOOTS_OWN} == CHATWOOTS_OWN
    # The logo is no longer served.
    assert httpx.get(f"{bundle['PAGE_ORIGIN']}/logo.png", timeout=20).status_code == 404
