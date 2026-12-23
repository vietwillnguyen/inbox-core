"""Splitting a reply for Zalo's 2,000-character limit, shared by both routes."""

from __future__ import annotations

from inbox_core.chatwoot.meta import split_reply

__all__ = ["MAX_REPLY_CHARACTERS", "reply_parts"]

MAX_REPLY_CHARACTERS = 2000
"""The longest text one Zalo message takes, on the Bot Platform and the OA API alike."""


def _fits(text: str) -> bool:
    return len(text) <= MAX_REPLY_CHARACTERS


def reply_parts(text: str) -> list[str]:
    """``text`` in parts of at most 2,000 characters, cut at a boundary where one exists."""
    return [part for part in split_reply(text, _fits) if part.strip()]
