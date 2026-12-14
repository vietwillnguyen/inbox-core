"""The owner's dashboard profile: the name the seed gives it, and uploading photos.

The seed names the owner after the organisation. An owner seeded before that
still has the old placeholder name, "Example Admin", which the next seed
replaces; a name the owner chose in Profile settings is kept. Photos go
through the proxy as the dashboard sends them, as multipart requests: the
owner's avatar to the profile API and a photo in a conversation to the
account's messages API.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest

from tests.demo_e2e.bundle import Visitor, demo

# A 1x1 PNG.
PHOTO = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="
)


def profile(bundle: dict[str, str]) -> dict[str, Any]:
    response = httpx.get(
        f"{bundle['CHAT_ORIGIN']}/api/v1/profile",
        headers={"api_access_token": bundle["CHATWOOT_ADMIN_TOKEN"]},
        timeout=20,
    )
    response.raise_for_status()
    found: dict[str, Any] = response.json()
    return found


def rename(bundle: dict[str, str], name: str) -> None:
    """Change the owner's name as Profile settings does."""
    response = httpx.put(
        f"{bundle['CHAT_ORIGIN']}/api/v1/profile",
        headers={"api_access_token": bundle["CHATWOOT_ADMIN_TOKEN"]},
        json={"profile": {"name": name}},
        timeout=20,
    )
    response.raise_for_status()


@pytest.fixture
def seeded_name(bundle: dict[str, str]) -> Iterator[str]:
    account = httpx.get(
        f"{bundle['CHAT_ORIGIN']}/api/v1/accounts/{bundle['CHATWOOT_ACCOUNT_ID']}",
        headers={"api_access_token": bundle["CHATWOOT_ADMIN_TOKEN"]},
        timeout=20,
    )
    account.raise_for_status()
    name = f"{account.json()['name']} Admin"
    yield name
    rename(bundle, name)


def test_the_owner_is_named_after_the_organisation(
    bundle: dict[str, str], seeded_name: str
) -> None:
    assert profile(bundle)["name"] == seeded_name


def test_the_seed_replaces_the_old_placeholder_name_and_keeps_the_owners_own(
    bundle: dict[str, str], seeded_name: str
) -> None:
    rename(bundle, "Example Admin")
    demo("seed")
    assert profile(bundle)["name"] == seeded_name

    rename(bundle, "Mai at the front desk")
    demo("seed")
    assert profile(bundle)["name"] == "Mai at the front desk"


def test_the_owner_uploads_a_profile_photo(bundle: dict[str, str]) -> None:
    response = httpx.put(
        f"{bundle['CHAT_ORIGIN']}/api/v1/profile",
        headers={"api_access_token": bundle["CHATWOOT_ADMIN_TOKEN"]},
        files={"profile[avatar]": ("me.png", PHOTO, "image/png")},
        timeout=30,
    )
    try:
        assert response.status_code == 200, response.text
        avatar = response.json()["avatar_url"]
        assert avatar
        # The stored photo is served back through the proxy too.
        photo = httpx.get(avatar, follow_redirects=True, timeout=30)
        assert photo.status_code == 200
        assert photo.headers["content-type"].startswith("image/")
    finally:
        httpx.delete(
            f"{bundle['CHAT_ORIGIN']}/api/v1/profile/avatar",
            headers={"api_access_token": bundle["CHATWOOT_ADMIN_TOKEN"]},
            timeout=20,
        )


def test_the_owner_sends_a_photo_in_a_conversation(
    bundle: dict[str, str], visitor: Callable[[], Visitor]
) -> None:
    person = visitor()
    person.say("Do you have this part?")
    response = httpx.post(
        f"{bundle['CHAT_ORIGIN']}/api/v1/accounts/{bundle['CHATWOOT_ACCOUNT_ID']}"
        f"/conversations/{person.conversation_id}/messages",
        headers={"api_access_token": bundle["CHATWOOT_ADMIN_TOKEN"]},
        data={"content": "This one?", "private": "true"},
        files={"attachments[]": ("part.png", PHOTO, "image/png")},
        timeout=30,
    )
    assert response.status_code == 200, response.text
    (attachment,) = response.json()["attachments"]
    assert attachment["file_type"] == "image"
    photo = httpx.get(attachment["data_url"], follow_redirects=True, timeout=30)
    assert photo.status_code == 200
