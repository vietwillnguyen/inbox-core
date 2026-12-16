"""The product's name and logo on the owner's dashboard, the client's on the widget.

demo.sh serves the product's logo (DEMO_PRODUCT_LOGO, by default inbox-core's
mark) beside the visitor's page, and the seed sets Chatwoot's branding to it
and DEMO_PRODUCT_NAME. The widget reads the same settings for its "Powered by"
line, which the seed hides with the account's disable_branding feature. The
client's logo, which DEMO_LOGO names here since the bundled shop has none, is
served beside the page and is the website inbox's avatar, which the widget's
header shows beside the client's name; without a logo the inbox has no avatar.
An empty DEMO_PRODUCT_LOGO puts Chatwoot's own back.
"""

from __future__ import annotations

import base64
import json
import re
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


PRODUCT_MARK = Path(__file__).resolve().parents[2] / "deploy" / "demo" / "brand" / "inbox-core.png"


def widget_hides_powered_by(html: str) -> bool:
    """Whether the widget page turns its "Powered by" line off."""
    return "disableBranding: true," in html


def widget_avatar(html: str) -> str:
    """The address of the image the widget's header shows; empty without one."""
    found = re.search(r"avatarUrl: '([^']*)',", html)
    assert found, "the widget page names no avatar setting"
    return found.group(1)


@pytest.fixture
def logo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The bundle seeded with a client's logo, then seeded again without one."""
    path = tmp_path / "mark.png"
    path.write_bytes(PNG)
    monkeypatch.setenv("DEMO_LOGO", str(path))
    demo("seed")
    yield path
    monkeypatch.delenv("DEMO_LOGO", raising=False)
    monkeypatch.delenv("DEMO_PRODUCT_LOGO", raising=False)
    demo("seed")


def test_the_dashboard_shows_the_product_and_the_widget_the_client(
    bundle: dict[str, str], logo: Path
) -> None:
    # The client's logo is served beside the page.
    client = httpx.get(f"{bundle['PAGE_ORIGIN']}/logo.png", timeout=20)
    assert client.status_code == 200
    assert client.content == logo.read_bytes()
    served = f"{bundle['PAGE_ORIGIN']}/product.png"
    image = httpx.get(served, timeout=20)
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/png"
    assert image.content == PRODUCT_MARK.read_bytes()

    name = organisation(bundle)
    page = sign_in_page(bundle)
    config = global_config(page)
    assert config["INSTALLATION_NAME"] == "inbox-core"
    # Chatwoot's emails, which contacts get too, keep the client's name.
    assert config["BRAND_NAME"] == name
    assert config["LOGO"] == config["LOGO_DARK"] == config["LOGO_THUMBNAIL"] == served
    # The bundled shop's page.toml names no website: the emails lead to its page.
    assert config["WIDGET_BRAND_URL"] == bundle["PAGE_ORIGIN"]
    assert config["DISPLAY_MANIFEST"] is False
    # The tab's title and icon, and none of Chatwoot's own icons beside it.
    assert "<title>\n      inbox-core\n    </title>" in page
    assert f'<link rel="icon" type="image/png" sizes="512x512" href="{served}">' in page
    assert "favicon-32x32.png" not in page

    # The widget reads the same settings, so its "Powered by" line is hidden;
    # its header shows the client's name, the website inbox's.
    html = widget_page(bundle)
    assert widget_hides_powered_by(html)
    assert f"websiteName: '{name}'," in html
    # And the client's logo beside it, the website inbox's avatar, which
    # Chatwoot serves resized through the proxy.
    avatar = widget_avatar(html)
    assert avatar.endswith("/logo.png")
    shown = httpx.get(avatar, follow_redirects=True, timeout=30)
    assert shown.status_code == 200
    assert shown.headers["content-type"] == "image/png"
    # A seed run again keeps the stored logo, and so its address.
    demo("seed")
    assert widget_avatar(widget_page(bundle)) == avatar


def test_without_a_client_logo_the_widget_shows_the_name_alone(
    bundle: dict[str, str], logo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert widget_avatar(widget_page(bundle))
    monkeypatch.delenv("DEMO_LOGO")
    demo("seed")
    html = widget_page(bundle)
    assert widget_avatar(html) == ""
    assert f"websiteName: '{organisation(bundle)}'," in html


def test_without_a_product_logo_chatwoot_shows_its_own_again(
    bundle: dict[str, str], logo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert global_config(sign_in_page(bundle))["INSTALLATION_NAME"] == "inbox-core"
    monkeypatch.setenv("DEMO_PRODUCT_LOGO", "")
    demo("seed")
    config = global_config(sign_in_page(bundle))
    assert {key: config[key] for key in CHATWOOTS_OWN} == CHATWOOTS_OWN
    # The product's logo is no longer served, and "Powered by" shows again.
    assert httpx.get(f"{bundle['PAGE_ORIGIN']}/product.png", timeout=20).status_code == 404
    assert not widget_hides_powered_by(widget_page(bundle))
