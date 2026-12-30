"""inbox_core.chatwoot.check_names: a check's contact name that only the service can make.

The send caps are skipped for a check's own messages, so a customer who could
make such a name would get unlimited automatic replies.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from inbox_core.chatwoot.check_names import CheckNames
from tests.chatwoot.conftest import TAB_SECRET

OTHER_SECRET = "o" * 40
MADE_AT = 1_798_670_000.0
"""A moment the names below are made at."""
HOUR = 3600.0


def made_at(moment: float, secret: str = TAB_SECRET) -> CheckNames:
    return CheckNames(secret, clock=lambda: moment)


def test_the_service_proves_a_name_it_made() -> None:
    names = made_at(MADE_AT)
    made = names.mint()
    # deploy/chatwoot/check_traffic.rb keeps Chatwoot away from Meta, and from
    # assigning the conversation, by this prefix.
    assert made.startswith("inbox-core-check-")
    assert names.proven(made)


def one_character_changed(name: str) -> str:
    return name[:-1] + ("1" if name.endswith("0") else "0")


@pytest.mark.parametrize(
    "made",
    [
        # What a visitor can type in the widget's pre-chat form: the prefix is public.
        lambda: "inbox-core-check-0123456789abcdef",
        lambda: made_at(MADE_AT, OTHER_SECRET).mint(),
        lambda: one_character_changed(made_at(MADE_AT).mint()),
    ],
    ids=["the prefix alone", "made by another service", "one character changed"],
)
def test_no_other_name_is_proven(made: Callable[[], str]) -> None:
    assert not made_at(MADE_AT).proven(made())


@pytest.mark.parametrize(
    ("later", "proven"),
    [(HOUR, True), (HOUR + 1, False)],
    ids=["an hour later", "past the hour"],
)
def test_a_made_name_proves_a_check_for_an_hour(later: float, proven: bool) -> None:
    # A check's contact the smoke test failed to delete stays in the dashboard,
    # where its name could be copied.
    made = made_at(MADE_AT).mint()
    assert made_at(MADE_AT + later).proven(made) is proven
