"""The assistant's name and icon: ``[agent]``.

Intent (the captain, on the console's Responses part): config keys ``[agent]``
name and icon, and the disclosure line can use the name, for example "Hi, I'm
Mai, the Vietnam Hearts assistant, an AI.".
"""

from __future__ import annotations

import copy
import tomllib
from typing import Any

import pytest

from inbox_core.config import AGENT_ICONS, MAX_AGENT_NAME, ClientConfig, ConfigError
from inbox_core.examples.demo import EXAMPLE_DIR

BASE: dict[str, Any] = tomllib.loads((EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8"))


def load(**changes: Any) -> ClientConfig:
    data = copy.deepcopy(BASE)
    for key, value in changes.items():
        data[key] = value
    return ClientConfig.from_mapping(data)


def test_a_client_with_no_agent_table_has_no_name_or_icon() -> None:
    config = load()
    assert (config.agent.name, config.agent.icon) == (None, None)


def test_name_and_icon_are_read() -> None:
    config = load(agent={"name": "Mai", "icon": "heart"})
    assert (config.agent.name, config.agent.icon) == ("Mai", "heart")


@pytest.mark.parametrize(
    ("agent", "problem"),
    [
        ({"name": ""}, "agent.name must be a non-empty string"),
        ({"name": "x" * (MAX_AGENT_NAME + 1)}, f"at most {MAX_AGENT_NAME} characters"),
        ({"name": " Mai"}, "one line of plain text"),
        ({"name": "Mai\nthe bot"}, "one line of plain text"),
        ({"name": "{agent}"}, "without braces"),
        ({"icon": "skull"}, "agent.icon must be one of heart, star, leaf, sun"),
        ({"colour": "red"}, "unknown key 'colour'"),
    ],
)
def test_a_bad_agent_is_refused_with_the_reason(agent: dict[str, Any], problem: str) -> None:
    with pytest.raises(ConfigError, match=problem):
        load(agent=agent)


def test_the_icons_are_the_ones_the_console_offers() -> None:
    assert AGENT_ICONS == ("heart", "star", "leaf", "sun")


def disclosure(text: str) -> dict[str, Any]:
    delivery: dict[str, Any] = copy.deepcopy(BASE["delivery"])
    delivery["disclosure"] = {"en": text}
    return delivery


def test_the_disclosure_line_says_the_agents_name() -> None:
    config = load(
        agent={"name": "Mai"},
        delivery=disclosure("Hi, I'm {agent}, the Brambleford assistant, an AI."),
    )
    assert config.disclosure_text("en") == "Hi, I'm Mai, the Brambleford assistant, an AI."
    assert config.disclosure_text("es") == "Hi, I'm Mai, the Brambleford assistant, an AI."


def test_a_disclosure_that_names_the_agent_needs_a_name() -> None:
    with pytest.raises(ConfigError, match=r"uses \{agent\} but agent.name is not set"):
        load(delivery=disclosure("Hi, I'm {agent}, an AI."))


def test_a_disclosure_without_the_placeholder_is_sent_as_written() -> None:
    config = load(delivery=disclosure("You are talking to a bot."))
    assert config.disclosure_text("en") == "You are talking to a bot."
