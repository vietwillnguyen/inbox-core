"""Quick replies over Instagram, which draws no buttons, against the real local stack.

Instagram direct messages come from the same stand-in for Meta as ``test_7_instagram.py``
(whose fixtures and helpers this reuses): Chatwoot's own code receives the signed webhook,
tells the service, and sends the service's reply to Instagram's send API, where the stand-in
records it. The module runs in draft mode, which sends a quick reply's fixed text at once.

It shows, for Chatwoot v4.20.3: the menu goes out as numbered text (an ``input_select`` message
is not drawn on Instagram), a bare number answers it, and a message that is only a button's words is
answered as that button. A Messenger or WhatsApp tap reaches the service as those words; test_14's
``test_chatwoot_turns_a_messenger_or_whatsapp_tap_into_the_buttons_words`` runs Chatwoot's own
parsers on a Messenger quick reply and a WhatsApp button and list reply, with no Meta stand-in.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from tests.e2e.stack import stack
from tests.e2e.test_7_instagram import (  # noqa: F401 - the fixtures are this module's too
    Instagram,
    instagram,
    seeded,
    sends,
    sent,
)

MODE = "draft"
pytestmark = pytest.mark.usefixtures("mode")

HOURS_REPLY = "We are open on Wednesdays from 5pm to 8pm and on Saturdays from 10am to 2pm."


@pytest.fixture(scope="module", autouse=True)
def quick_replies() -> Iterator[None]:
    stack("quick", "on")
    yield
    stack("quick", "off")


def text_of(send: dict[str, object]) -> str:
    body: Any = send["body"]
    return str(body["message"]["text"])


def test_a_greeting_gets_a_numbered_menu_and_a_bare_number_is_the_tap(
    instagram: Instagram,  # noqa: F811
) -> None:
    visitor = instagram.visitor()
    instagram.says(visitor, text="hello")
    report = instagram.run(sent(visitor, 1), profiles=(visitor,))
    (menu,) = sends(report)
    assert text_of(menu).startswith("Welcome to the Brambleford Tool Library.")
    assert "1. Opening hours" in text_of(menu)
    assert "2. Where are you" in text_of(menu)
    assert "Reply with a number." in text_of(menu)
    assert "quick_replies" not in str(menu["body"])

    instagram.says(visitor, text="1")
    report = instagram.run(sent(visitor, 2))
    answer = sends(report)[-1]
    assert text_of(answer).startswith(HOURS_REPLY)
    assert "1. Where are you" in text_of(answer)


def test_a_number_nobody_offered_goes_the_normal_way(instagram: Instagram) -> None:  # noqa: F811
    visitor = instagram.visitor()
    instagram.says(visitor, text="hello")
    instagram.run(sent(visitor, 1), profiles=(visitor,))
    instagram.says(visitor, text="9")
    report = instagram.run(
        f"of.({visitor!r}).messages.where(private: true).count >= 1 || "
        f"of.({visitor!r}).label_list.include?('draft-pending') || "
        f"of.({visitor!r}).label_list.include?('handoff')"
    )
    assert all(HOURS_REPLY not in text_of(s) for s in sends(report))


def test_a_buttons_words_typed_on_instagram_are_answered_as_that_button(
    instagram: Instagram,  # noqa: F811
) -> None:
    visitor = instagram.visitor()
    instagram.says(visitor, text="Opening hours")
    report = instagram.run(sent(visitor, 1), profiles=(visitor,))
    (answer,) = sends(report)
    assert text_of(answer).startswith(HOURS_REPLY)
