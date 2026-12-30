"""What a trial of one typed message found: the pipeline's steps as a dry run.

:meth:`inbox_core.pipeline.Pipeline.try_message` runs the guards, the identity
answer, triage, the tier rules, the handler and the reply checks on a message
someone typed, and says what the pipeline would then do. It sends nothing,
reads and writes no conversation in the store, emits no audit record and tells
nobody. The model calls it makes (triage and the answer) are real, so a trial
costs what one message costs.

The typed text and the reply it drafts go back to the person who typed it and
nowhere else. Nothing here keeps them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

__all__ = ["Trial", "TrialEntry", "TrialOutcome"]

TrialOutcome = Literal[
    "would_send",
    "would_hold",
    "would_hand_off",
    "would_skip",
    "would_drop",
]
"""What the pipeline would do with the typed message under its current delivery mode."""


@dataclass(frozen=True)
class TrialEntry:
    """A knowledge entry the trial looked at: its id, score and whether the reply used it."""

    id: str
    score: float | None
    used: bool


@dataclass(frozen=True)
class Trial:
    """Every step of one dry run, in the order the pipeline takes them.

    ``tier`` is empty for a message a guard dropped or stopped before triage.
    ``reply`` is the text that would go out, empty when nothing would. ``mode``
    is the delivery mode the trial ran under and ``mode_from`` where it was set.
    ``reason`` is the pipeline's own short phrase for a hand-off or a hold, with
    no message text in it.

    A message that is a quick reply (:mod:`inbox_core.quick_replies`) sets ``quick_reply`` to
    its button's id, or ``welcome`` for a greeting, ``quick_entry`` to the knowledge entry it
    answers from and ``menu`` to the words of the buttons that would go with the reply. The
    model is never asked for it, so a button with no reply in the language leaves ``reply``
    empty: the model would answer from the entry alone, which a trial does not spend a call on.
    """

    outcome: TrialOutcome
    mode: str
    mode_from: str
    guard: str = ""
    identity_answer: bool = False
    history_skipped: bool = True
    category: str = ""
    language: str = ""
    confidence: float | None = None
    classifier: str = ""
    tier: str = ""
    model_asked: bool = False
    handler: str = ""
    reason: str = ""
    follow_up: tuple[str, ...] = ()
    signals: tuple[str, ...] = ()
    """The yes-or-no signals the classifier raised, by the name a golden case expects them under."""
    unsure: bool = False
    """The model answered, but below the confidence a test assumes, so a person got the message."""
    knowledge: tuple[TrialEntry, ...] = ()
    checks: tuple[str, ...] = ()
    reply: str = field(default="", repr=False)
    disclosure: str = field(default="", repr=False)
    held_because: str = ""
    tags: tuple[str, ...] = ()
    quick_reply: str = ""
    quick_entry: str = ""
    menu: tuple[str, ...] = ()
