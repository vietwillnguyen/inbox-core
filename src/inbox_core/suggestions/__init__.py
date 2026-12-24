"""Suggested answers learned from people's replies, checked in code and kept for an administrator.

When a person answers a question the assistant could not, the core writes one suggested
question-and-answer entry from that person's own words, checks it in code and keeps it, encrypted,
until an account administrator approves, edits or rejects it. Nothing a suggestion says reaches
a visitor before that. The parts:

* :mod:`inbox_core.suggestions.types`: the records, the store protocol and the model's contract.
* :mod:`inbox_core.suggestions.triggers`: which replies count, from the record.
* :mod:`inbox_core.suggestions.checks`: the rules an entry passes in code.
* :mod:`inbox_core.suggestions.writer`: the sweep that writes a due suggestion with one model call.
* :mod:`inbox_core.suggestions.admin`: list, edit, try, approve and reject.

Privacy: the model sees the handed-off message and the person's own messages, and so the model
provider does. A log, an exception or an audit record holds only ids, codes and counts.
"""

from __future__ import annotations

from inbox_core.suggestions.admin import (
    AnswerHome,
    AnswerNotFoundError,
    ApprovedAnswer,
    ApprovedAnswerBook,
    NotWaitingError,
    SuggestionAdmin,
    SuggestionNotFoundError,
    SuggestionRefusedError,
    TrialAnswer,
    TrialUnavailableError,
)
from inbox_core.suggestions.checks import CheckedEntry, Failed, check_entry
from inbox_core.suggestions.triggers import (
    QUIET_HOURS,
    count_edited_send,
    count_person_reply,
    record_hand_off_code,
)
from inbox_core.suggestions.types import (
    REJECT_REASONS,
    TRIGGERS,
    Candidate,
    NoHomeError,
    Suggester,
    SuggestionActivity,
    SuggestionDraft,
    SuggestionRequest,
    SuggestionStore,
    SuggestionUnavailable,
    SuggestionView,
)
from inbox_core.suggestions.writer import (
    EvidenceReader,
    EvidenceUnavailable,
    PersonWords,
    SuggestionWriter,
    WriteReport,
)

__all__ = [
    "QUIET_HOURS",
    "REJECT_REASONS",
    "TRIGGERS",
    "AnswerHome",
    "AnswerNotFoundError",
    "ApprovedAnswer",
    "ApprovedAnswerBook",
    "Candidate",
    "CheckedEntry",
    "EvidenceReader",
    "EvidenceUnavailable",
    "Failed",
    "NoHomeError",
    "NotWaitingError",
    "PersonWords",
    "Suggester",
    "SuggestionActivity",
    "SuggestionAdmin",
    "SuggestionDraft",
    "SuggestionNotFoundError",
    "SuggestionRefusedError",
    "SuggestionRequest",
    "SuggestionStore",
    "SuggestionUnavailable",
    "SuggestionView",
    "SuggestionWriter",
    "TrialAnswer",
    "TrialUnavailableError",
    "WriteReport",
    "check_entry",
    "count_edited_send",
    "count_person_reply",
    "record_hand_off_code",
]
