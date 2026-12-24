"""An edit published through the console's settings endpoints is what the website widget draws.

Intent (INC-171, the quick replies editor): the editor publishes through the settings version
endpoints; on the real local stack the next greeting's menu in the real widget carries the
edited words, a tap on an edited button is answered from its knowledge entry, and the settings
read the editor uses lists the entries the stack's knowledge holds.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from tests.e2e.stack import Visitor, stack, tab, until

pytestmark = pytest.mark.usefixtures("mode")
MODE = "auto"


@pytest.fixture(scope="module", autouse=True)
def quick_replies() -> Iterator[None]:
    stack("quick", "on")
    yield
    stack("quick", "off")


@pytest.fixture
def session(tokens: dict[str, str]) -> str:
    response = tab("POST", "/tab/session", body={"chatwoot_token": tokens["CHATWOOT_ADMIN_TOKEN"]})
    assert response.status_code == 200, response.text
    return str(response.json()["session_token"])


def live(session: str) -> dict[str, Any]:
    response = tab("GET", "/tab/assistant/settings", session=session)
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_an_edited_button_published_from_the_editor_is_drawn_and_answered_by_the_widget(
    session: str, visitor: Callable[[], Visitor]
) -> None:
    before = live(session)
    entries = {e["id"]: e for e in before["quick_reply_entries"]}
    assert entries["TL-01"]["replies"]["en"].startswith("We are open")
    draft = copy.deepcopy(before["settings"])
    hours = next(b for b in draft["quick_replies"]["buttons"] if b["id"] == "hours")
    hours["words"]["en"] = "Hours and days"
    published = tab(
        "POST",
        "/tab/assistant/settings/publish",
        session=session,
        body={"settings": draft, "base": before["version"], "note": "editor e2e"},
    )
    assert published.status_code == 200, published.text
    try:
        person = visitor()
        person.say("hello")
        menu = until(lambda: next(iter(person.menus()), None), timeout=30)
        items = menu["content_attributes"]["items"]
        assert items[0]["title"] == "Hours and days"
        person.submit(int(menu["id"]), items[0]["title"], items[0]["value"])
        answers = until(lambda: person.replies()[1:] or None, timeout=30)
        assert answers[0] == entries["TL-01"]["replies"]["en"]
    finally:
        after = live(session)
        tab(
            "POST",
            "/tab/assistant/settings/publish",
            session=session,
            body={"settings": before["settings"], "base": after["version"], "note": "restore"},
        )
