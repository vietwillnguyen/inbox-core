"""deploy/demo/smoke.py: what the deploy gate accepts when answers are held for a person.

The records are shaped as the service's audit log writes them
(inbox_core.pipeline.AuditRecord): ``decision`` is ``answered``, ``answer_held``
or ``handed_off``, and ``delivery`` is ``held`` or ``sent``.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("smoke", ROOT / "deploy" / "demo" / "smoke.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


smoke = _load()

HELD = {"decision": "answer_held", "delivery": "held", "sources": ["QCW-hours"]}
# The classifier could not be reached: the visitor gets the holding message.
HANDED_OFF = {"decision": "handed_off", "delivery": "sent", "sources": []}
HOLDING = ["Thanks for your message. A person will get back to you soon."]


def test_the_shop_in_draft_mode_passes_with_an_answer_held_with_its_sources() -> None:
    assert all(smoke.judge_decision(HELD, [], "QCW-", held=True))


def test_the_shop_in_draft_mode_fails_when_the_question_is_handed_off() -> None:
    assert not all(smoke.judge_decision(HANDED_OFF, HOLDING, "QCW-", held=True))


def test_the_shop_in_draft_mode_fails_when_the_held_answer_keeps_no_shop_source() -> None:
    record = {**HELD, "sources": ["other-1"]}
    assert not all(smoke.judge_decision(record, [], "QCW-", held=True))


def test_a_held_answer_that_still_reached_the_visitor_fails() -> None:
    assert not all(smoke.judge_decision(HELD, ["We open at nine."], "QCW-", held=True))


def test_off_mode_and_another_client_accept_a_hand_off_with_its_holding_message() -> None:
    assert all(smoke.judge_decision(HANDED_OFF, HOLDING, "QCW-"))
    assert all(smoke.judge_decision(HANDED_OFF, HOLDING, ""))


def test_a_hand_off_whose_holding_message_never_arrived_fails_even_when_lenient() -> None:
    assert not all(smoke.judge_decision(HANDED_OFF, [], ""))
