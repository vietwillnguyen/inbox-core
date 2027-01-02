"""The pipeline: guard, triage, handle, deliver, hand off, and one audit record.

Every message takes the same steps, in this order:

1. **Dedupe.** A message already handled is a ``duplicate`` and nothing happens.
2. **Record.** The conversation and the inbound row are written before any
   side effect. A conversation a person owns is ``left_for_person``.
3. **Guard.** A guard may drop the message or send it straight to a person.
   A quiet hand-off (:attr:`inbox_core.guards.GuardVerdict.quiet`) sends the
   sender nothing, not even the holding message: it is machine mail a person
   must read, such as an email security notice.
   A message that only asks whether the assistant is a bot gets the fixed,
   honest identity answer (:mod:`inbox_core.fixed_replies`) here, with no
   model call, like the holding message: sent in ``draft`` mode too, within
   the send caps but not the per-conversation reply cap, nothing in ``off``.
   It is not counted against that cap either, so the visitor's next question
   can still be answered.
   **Quick reply.** Right after that, a tap, a button's words or listed phrase,
   a bare number answering a numbered menu, or a greeting alone is answered
   from one knowledge entry (:mod:`inbox_core.quick_replies`): its fixed
   ``Reply:`` text, or the model asked with that one entry alone, with no
   classifier call. "Talk to a person" hands off. A greeting's welcome menu is
   not counted against the per-conversation reply cap.
4. **Read the conversation so far.** A client that sets ``[history]`` has the
   pipeline's :class:`inbox_core.history.HistoryReader` give the last few
   earlier messages (:mod:`inbox_core.history`), which the classifier and the
   answer generator are shown. If they cannot be read, the message goes to a
   person: an answer written blind could repeat an earlier one.
   **Triage.** The classifier reports signals (with bounded retries; if it
   stays unavailable, the message goes to a person) and ``derive_tier``
   decides. With history it also reports whether the sender says an earlier
   answer did not help or asks the same thing again, and either hands the
   message to a person: the hand-off after one answer that did not land.
   ``delivery.max_bot_replies_per_conversation`` then only stops loops.
   An email that triage skips but whose subject is about security, a
   vulnerability, a sign-in or an account
   (:func:`inbox_core.channels.email.is_security_notice`) goes to a person
   under the fallback category instead, quietly, like the guards' security
   notices.
5. **Handle and deliver.** Only an ``auto_answer`` message reaches a handler,
   and only within the per-conversation reply cap. Its reply goes through
   :class:`inbox_core.delivery.Delivery`, which applies the mode and the
   caps. The reply never names the knowledge entries it was
   written from: they go into the audit record's ``sources``, the held draft,
   and, once an answer is sent, a staff-only note through the channel's
   hand-off actions. A client that sets ``delivery.show_sources`` gets one
   line linking to the entries' public pages instead (see
   :func:`with_public_links`), never an id or title.
   Every reply's prices are checked against the passages it cites
   (:mod:`inbox_core.prices`) before delivery, for every client: a price no
   cited passage states hands the message to ``needs_executive``. So are its
   payment details (:mod:`inbox_core.payments`): an account number, payment
   handle, payment link or payment code no cited passage states hands the
   message to ``needs_executive`` too.
6. **Hand off.** Everything else - an escalating tier, a handler that declined
   or failed, a failed delivery, delivery being off - is handed to a person: a
   holding message (none for a quiet hand-off), a notification, and the
   conversation paused. The holding message is the client's fixed text, so it
   goes through delivery as ``fixed_text``: sent in draft mode too, in any
   language the client wrote it in, within the caps; nothing in ``off``. It is
   not counted against the per-conversation reply cap, which bounds answers.
7. **Notify.** With ``notifications`` (:mod:`inbox_core.notify`), a finished
   hand-off and a held draft are announced, best effort: a failure is recorded
   as ``notification`` in ``handoff_failures`` and changes nothing else.

**Stepping back in.** A paused conversation is normally ``left_for_person``.
For a channel that reports every person's reply (``sees_person_replies``),
a conversation still paused after a hand-off is one nobody has answered.
When the visitor writes in one whose hand-off is at least
``delivery.reengage_after_hours`` old (by the store's timestamps: when it
was paused, and when this message was recorded), the message goes through
the steps above as if the assistant had it. An answer is sent (or held) as
usual and the conversation stays handed off, its pause time unchanged, so
reminders keep tracking the hand-off nobody answered and the visitor's next
message is stepped into the same way; anything that would be handed off is
handed off again with the still-waiting note instead of the holding message,
which pauses the conversation afresh, so that note goes out at most once per
quiet period. Neither the holding message nor that note counts against the
per-conversation reply cap, so under the default cap of one the first
question stepped into can still be answered. A retry of the same message reaches
the same decision from the same rows. The audit record is tagged
``reengaged`` and staff see a note saying it stepped back in. ``0`` hours
turns it off, and a person's reply (``paused_manual``) always keeps it off.

**Saying it is automated.** A client that sets ``delivery.disclosure`` has its
line (such as "You are talking to the Example Shop bot.") put before the
assistant's first automatic reply in a conversation, and again at the start
of each later stretch of automatic replies: the first after a hand-off or a
person's reply (stepping back in, or a person handing the conversation back
with :meth:`Pipeline.resume`), after a person sent a held draft, and after
``delivery.disclosure_after_hours`` (24 by default) without an automatic
reply. An automatic reply is one delivery sent on its own: an answer, the
holding message, the still-waiting note or the identity answer, which says it
already and so goes without the line. A held draft never has it, whoever
sends it: a person who sends a draft sends it as their own. Whether a stretch
starts is read from the store's rows, not remembered, so a retry of the same
message decides the same way, and a message whose earlier attempt may have
reached the visitor (``sent``, ``pending`` or ``failed`` rows) is not given it
again. Within one message it goes on the first delivery sent and no later one,
so a holding message after a failed answer does not repeat it. The stored
reply is the reply's own text; the audit record is tagged ``disclosed``.

It fails closed. If a person cannot be told, the message is left unhandled
(``incomplete``) so it is retried, and the conversation is not paused. Any
unexpected error is reported the same way.

**A mode per channel and per inbox.** Each message's delivery mode is
decided from where it came in (:attr:`IncomingMessage.channel_kind` and
:attr:`IncomingMessage.inbox`) by :class:`inbox_core.delivery.DeliveryModes`:
the runtime override first, then the client's ``[delivery]``, the inbox's
mode before the channel's before the mode for every channel. The audit record
keeps the mode and where it came from (``mode_from``, such as
``client channel email``), and every note to staff (an answer's sources, a
held draft, a hand-off) says it too.

Exactly one :class:`AuditRecord` is emitted per call to :meth:`Pipeline.process`.
It holds ids, the category, tier, decision, handler, mode and delivery outcome,
and never any message content. Log lines carry ids, decisions and exception
type names only.
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

from inbox_core.alerts import OperatorAlerts, model_failure_kind
from inbox_core.channels.email import SECURITY_NOTICE, EmailDetails, is_security_notice
from inbox_core.checks import check_reply
from inbox_core.config import ClientConfig, ConfigError, DeliveryPolicy, QuickButton
from inbox_core.delivery import (
    HANDLER_APPROVAL,
    Delivery,
    DeliveryMode,
    DeliveryModes,
    DeliveryResult,
    InMemorySendCaps,
    ModeChoice,
    ModeSettings,
    ReplySink,
    Route,
    SendCaps,
    choose_route,
)
from inbox_core.fixed_replies import identity_question
from inbox_core.guards import Guard, SenderFloodGuard, default_guards, run_guards
from inbox_core.handlers import (
    MISSING_KNOWLEDGE_CODES,
    Handler,
    HandlerRegistry,
    HandlerRequest,
    Retrieved,
    Source,
)
from inbox_core.handoff import (
    HandOffActions,
    HandOffPurpose,
    HandOffRequest,
    NoHandOffActions,
    handoff_labels,
    handoff_note,
)
from inbox_core.history import HistoryReader, bound_turns
from inbox_core.messages import IncomingMessage, OutboundReply
from inbox_core.notify import Notifications
from inbox_core.observability import report_bug
from inbox_core.on_demand import DraftRefusedError, OnDemandResult, draft_reply
from inbox_core.quick_replies import QUICK_REPLY, Match, MenuOffer, Plan, QuickReplies
from inbox_core.retention import audit_file_lock
from inbox_core.review import DraftReview
from inbox_core.store import (
    FIXED_KINDS,
    HOLDING_KIND,
    IDENTITY,
    QUICK_REPLY_KIND,
    QUICK_WELCOME_KIND,
    STILL_WAITING_KIND,
    Conversation,
    ConversationStore,
    StoredMessage,
    StoreSendCaps,
    as_naive_utc,
)
from inbox_core.suggestions.triggers import count_person_reply, record_hand_off_code
from inbox_core.suggestions.types import SuggestionStore
from inbox_core.triage import (
    RetryingClassifier,
    Tier,
    TriageClassifier,
    TriageDecision,
    TriageSignals,
    TriageUnavailable,
    decide,
    deciding_row,
    derive_tier,
    escalation_reason,
)
from inbox_core.trial import Trial, TrialEntry, TrialOutcome

__all__ = [
    "AuditRecord",
    "AuditSink",
    "Decision",
    "Escalation",
    "InMemoryAuditSink",
    "JsonlAuditSink",
    "LoggingAuditSink",
    "Notifier",
    "Pipeline",
    "Trial",
    "with_public_links",
]

logger = logging.getLogger("inbox_core.pipeline")

Decision = Literal[
    "duplicate",
    "left_for_person",
    "dropped",
    "skipped",
    "answered",
    "answer_held",
    "handed_off",
    "incomplete",
    "person_replied",
    "busy",
]
"""What the pipeline did with a message; ``person_replied`` comes from ``person_replied``."""

UNAVAILABLE = "unavailable"
REENGAGED = "reengaged"
"""The audit tag of a message the assistant stepped back in for."""
DISCLOSED = "disclosed"
"""The audit tag of a message whose reply was sent with the client's disclosure line."""
PERSON_HAS_IT = frozenset({"handed_off", "left_for_person"})
"""Inbound outcomes that mean a person had the conversation after the reply before them."""
SENT_BY_A_PERSON = frozenset({"sent_as_written", "sent_edited"})
"""Review outcomes of a held draft a person sent."""

UNSTATED_PRICE = "the reply states a price that no knowledge entry it cites states"
"""Why a reply was handed off under ``published_prices_only``."""
UNSTATED_PAYMENT = "the reply gives payment details that no knowledge entry it cites states"
"""Why a reply with an account number, handle, link or code no cited entry states was handed off."""


@dataclass(frozen=True)
class Escalation:
    """What a person is told when a message is handed to them. Ids and reasons only."""

    channel: str
    thread_key: str
    message_id: str
    conversation_id: int | None
    category: str
    tier: str
    reason: str


@runtime_checkable
class Notifier(Protocol):
    """Tells a person about a hand-off. Raises if they could not be told."""

    def notify(self, escalation: Escalation) -> None:
        """Deliver ``escalation`` to whoever handles this inbox."""
        ...


@dataclass(frozen=True)
class AuditRecord:
    """One message's outcome. Holds no message content, by construction.

    ``at`` is naive UTC in ISO format. ``delivery`` is ``none``, ``held``,
    ``sent``, ``failed`` or empty when nothing was attempted.
    ``handoff_failures`` names the best-effort hand-off steps that failed
    (see :mod:`inbox_core.handoff`), and ``notification`` when a notification
    could not be sent. ``notifications`` lists each notification attempted as
    ``<event>:<outcome>``, such as ``hand_off:sent``, ``draft_held:quiet`` or
    ``hand_off:failed``.

    ``retrieved`` is every knowledge entry a retrieving handler looked at for
    this message, with its score and whether it was used: given to the
    generator when answering from retrieved passages (it cleared the minimum
    score or was a phrase match, was current, and was within the handler's
    limit), or cited by the answer when answering from the whole knowledge
    (see :class:`inbox_core.handlers.Retrieved`). ``checks`` is the reply's
    post-check outcomes (``payments:none``, ``prices:stated``,
    ``prices:unstated`` and so on; see :mod:`inbox_core.checks`), so a live
    answer or refusal can be traced without running retrieval again. Both are
    empty when no handler ran or it retrieved nothing, and both were added
    later: a reader must accept records without them.

    ``mode`` is the delivery mode the message was handled under and
    ``mode_from`` where it was set, as ``<layer> <level>``: ``override`` or
    ``client``, then ``global``, ``channel <kind>`` or ``inbox <id>`` (see
    :class:`inbox_core.delivery.ModeChoice`). ``mode_from`` was added later
    too, so a reader must accept records without it.

    ``reason_code`` is the handler's hand-off code (:data:`inbox_core.handlers.HANDOFF_CODES`):
    ``low_score``, ``context_insufficient`` and ``nothing_cited`` say the knowledge lacked the
    answer. It is empty for every other reason, and for records written before it was added.

    ``check`` is true for a message from a contact named like a check
    (:attr:`IncomingMessage.check`), which a report of real traffic leaves out; records
    written before it was added read as false.
    """

    at: str
    channel: str
    thread_key: str
    message_id: str
    conversation_id: int | None
    category: str
    tier: str
    confidence: float | None
    classifier: str
    decision: Decision
    reason: str
    handler: str
    mode: str
    delivery: str
    held_because: str
    sources: tuple[str, ...]
    guard: str
    tags: tuple[str, ...]
    handoff_failures: tuple[str, ...] = ()
    notifications: tuple[str, ...] = ()
    retrieved: tuple[Retrieved, ...] = ()
    checks: tuple[str, ...] = ()
    mode_from: str = ""
    history_turns: int = 0
    history_answers: int = 0
    follow_up: tuple[str, ...] = ()
    bot_replies: int | None = None
    reply_cap: int | None = None
    check: bool = False
    reason_code: str = ""

    def to_dict(self) -> dict[str, object]:
        """A JSON-ready dictionary."""
        data = asdict(self)
        data["sources"] = list(self.sources)
        data["tags"] = list(self.tags)
        data["handoff_failures"] = list(self.handoff_failures)
        data["notifications"] = list(self.notifications)
        data["retrieved"] = [asdict(entry) for entry in self.retrieved]
        data["checks"] = list(self.checks)
        data["follow_up"] = list(self.follow_up)
        return data


@runtime_checkable
class AuditSink(Protocol):
    """Where audit records go."""

    def emit(self, record: AuditRecord) -> None:
        """Keep ``record``."""
        ...


@dataclass
class InMemoryAuditSink:
    """Keeps records in a list. For tests and demos."""

    records: list[AuditRecord] = field(default_factory=list)

    def emit(self, record: AuditRecord) -> None:
        """Append ``record``."""
        self.records.append(record)


class JsonlAuditSink:
    """Appends one JSON line per record to a file."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def emit(self, record: AuditRecord) -> None:
        """Append ``record`` as one line, under :func:`audit_file_lock`."""
        line = json.dumps(record.to_dict(), sort_keys=True) + "\n"
        with audit_file_lock(self.path), self.path.open("a", encoding="utf-8") as handle:
            handle.write(line)


class LoggingAuditSink:
    """Writes each record as JSON to a logger (``inbox_core.audit`` by default)."""

    def __init__(self, logger_name: str = "inbox_core.audit", level: int = logging.INFO) -> None:
        self._logger = logging.getLogger(logger_name)
        self._level = level

    def emit(self, record: AuditRecord) -> None:
        """Log ``record``."""
        self._logger.log(self._level, "audit %s", json.dumps(record.to_dict(), sort_keys=True))


def with_public_links(text: str, sources: Sequence[Source], label: str) -> str:
    """``text`` with one line linking to its sources' public pages, if any have one.

    Only sources with a ``url`` are linked, each page once, in the order the
    sources came; the line is ``label`` and the links (``More: https://...``).
    No id or title is ever added, and with no page there is no line. The
    pipeline applies this, when the client sets ``delivery.show_sources``,
    before delivery decides to send or hold, so a held draft shows the reviewer
    the line and the text a person approves is the text sent.
    """
    links = list(dict.fromkeys(source.url for source in sources if source.url))
    if not links:
        return text
    return f"{text}\n\n{label} {', '.join(links)}"


class _HistoryUnavailable(Exception):  # noqa: N818 - private control flow, not an error type
    """The conversation so far could not be read; a person must have the message."""


class _Incomplete(Exception):  # noqa: N818 - private control flow, not an error type
    """A person could not be told. The message stays unhandled for a retry."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Unfinished(Exception):  # noqa: N818 - private control flow, not an error type
    """An earlier attempt to deliver this reply did not finish; do not repeat it."""


class _PersonTookOver(Exception):  # noqa: N818 - private control flow, not an error type
    """A person replied while this message was being processed; stay silent."""


PERSON_REPLIED = "a person replied in this conversation"
HISTORY_UNAVAILABLE = "history:unavailable"
"""The audit tag of a message handed off because the conversation so far could not be read."""
HISTORY_UNAVAILABLE_REASON = "the conversation so far could not be read"


@dataclass
class _Draft:
    """The audit record being built while one message is processed."""

    message: IncomingMessage
    choice: ModeChoice
    conversation_id: int | None = None
    category: str = ""
    tier: str = ""
    confidence: float | None = None
    classifier: str = ""
    decision: Decision = "incomplete"
    reason: str = ""
    handler: str = ""
    delivery: str = ""
    held_because: str = ""
    sources: tuple[str, ...] = ()
    cited: tuple[Source, ...] = ()
    guard: str = ""
    tags: tuple[str, ...] = ()
    handoff_failures: list[str] = field(default_factory=list)
    notifications: list[str] = field(default_factory=list)
    retrieved: tuple[Retrieved, ...] = ()
    checks: tuple[str, ...] = ()
    lease_owner: str = ""
    escalate_to: Tier | None = None
    reengaged_after: float | None = None
    disclosure_due: bool = False
    disclosed: bool = False
    history_turns: int = 0
    history_answers: int = 0
    follow_up: tuple[str, ...] = ()
    bot_replies: int | None = None
    reply_cap: int | None = None
    reason_code: str = ""
    row: str = ""
    """The Who answers row that decided the hand-off, as :func:`deciding_row` names it."""
    quiet: bool = False
    """A hand-off that sends the sender nothing: machine mail a person must read."""

    @property
    def mode(self) -> DeliveryMode:
        return self.choice.mode

    @property
    def titles(self) -> dict[str, str]:
        return {source.id: source.title for source in self.cited}

    def take(self, decision: TriageDecision) -> None:
        self.category = decision.category
        self.tier = decision.tier
        self.confidence = round(float(decision.confidence), 4)
        self.classifier = decision.classifier
        self.follow_up = tuple(
            name
            for name, found in (
                ("says_unhelpful", decision.says_unhelpful),
                ("repeats_question", decision.repeats_question),
            )
            if found
        )

    def freeze(self, at: datetime) -> AuditRecord:
        return AuditRecord(
            at=as_naive_utc(at).isoformat(),
            channel=self.message.channel,
            thread_key=self.message.thread_key,
            message_id=self.message.provider_message_id,
            conversation_id=self.conversation_id,
            category=self.category,
            tier=self.tier,
            confidence=self.confidence,
            classifier=self.classifier,
            decision=self.decision,
            reason=self.reason,
            handler=self.handler,
            mode=self.choice.mode.value,
            delivery=self.delivery,
            held_because=self.held_because,
            sources=self.sources,
            guard=self.guard,
            tags=(
                *self.tags,
                *((REENGAGED,) if self.reengaged_after is not None else ()),
                *((DISCLOSED,) if self.disclosed else ()),
            ),
            handoff_failures=tuple(self.handoff_failures),
            notifications=tuple(self.notifications),
            retrieved=self.retrieved,
            checks=self.checks,
            mode_from=self.choice.source,
            history_turns=self.history_turns,
            history_answers=self.history_answers,
            follow_up=self.follow_up,
            bot_replies=self.bot_replies,
            reply_cap=self.reply_cap,
            check=self.message.check,
            reason_code=self.reason_code,
        )


class _Pin:
    """Holds one call to the parts that were live when it began."""

    def __init__(self, pipeline: Pipeline) -> None:
        self._pipeline = pipeline
        self._outer: _Parts | None = None

    def __enter__(self) -> None:
        local = self._pipeline._pinned
        self._outer = getattr(local, "parts", None)
        if self._outer is None:
            local.parts = self._pipeline._live

    def __exit__(self, *exc: object) -> None:
        self._pipeline._pinned.parts = self._outer


@dataclass(frozen=True)
class _Parts:
    """What a client's settings build: replaced as one unit when the settings change."""

    config: ClientConfig
    classifier: TriageClassifier
    retrying: RetryingClassifier
    handlers: HandlerRegistry
    notifications: Notifications | None
    alerts: OperatorAlerts | None
    history: HistoryReader | None
    modes: DeliveryModes
    delivery: Delivery
    suggestions: SuggestionStore | None


class Pipeline:
    """Processes one message at a time through the steps in the module docstring.

    ``caps`` defaults to :class:`inbox_core.store.StoreSendCaps` over ``store``
    with the limits from the configuration. ``guards`` defaults to
    :func:`inbox_core.guards.default_guards`; pass your own list (usually the
    defaults plus channel guards) to change it. ``mode_override`` is the
    runtime layer of delivery modes (see the module docstring, "A mode per
    channel and per inbox"): a :class:`inbox_core.delivery.ModeSettings`, or
    one :class:`inbox_core.delivery.DeliveryMode` for every channel, as read
    with :func:`inbox_core.delivery.parse_mode`. ``handoff_actions`` is the
    channel's shared-inbox side of a hand-off (see :mod:`inbox_core.handoff`);
    without it nothing beyond the holding message and the notifier happens.
    ``notifications`` (see :mod:`inbox_core.notify`, usually from
    :func:`inbox_core.notify.build_notifications`) announces finished
    hand-offs and held drafts, best effort; unlike ``notifier``, its failure
    never leaves a message unhandled. ``alerts`` (see :mod:`inbox_core.alerts`)
    tells the operator, once a day, that the classifier could not be reached,
    as when the model's daily budget is spent; best effort as well, recorded
    as ``<kind>:sent`` or ``<kind>:failed`` in the audit record's
    ``notifications``. ``sees_person_replies`` says the channel calls
    :meth:`person_replied` for every reply a person makes, so a conversation
    still paused after a hand-off is one nobody answered and the assistant
    may step back in (see the module docstring); off unless the channel says so.
    ``history`` reads the conversation so far for a client that sets
    ``[history]`` (:mod:`inbox_core.history`); required then, ignored otherwise.
    ``quick_replies`` answers a tap or a matching message from one knowledge entry, right after
    the identity question (:mod:`inbox_core.quick_replies`); a client with no ``[quick_replies]``
    buttons is unaffected.

    Concurrency: each call takes the conversation's lease in the store before
    it reads or changes anything in that conversation, waiting up to
    ``lease_wait`` seconds (polling every ``lease_poll``), and holds it for at
    most ``lease_ttl`` unless renewed. A call that cannot get it returns
    ``busy`` with nothing done, and the message stays unhandled for a retry.
    The lease is renewed immediately before every delivery, and a call that
    lost it delivers nothing (``incomplete``). ``lease_ttl`` must exceed the
    longest a call can take between two deliveries (classifier retries
    included); see ``docs/design.md``.
    """

    def __init__(
        self,
        *,
        config: ClientConfig,
        classifier: TriageClassifier,
        handlers: HandlerRegistry,
        sink: ReplySink,
        store: ConversationStore,
        notifier: Notifier,
        audit: AuditSink,
        caps: SendCaps | None = None,
        guards: Iterable[Guard] | None = None,
        mode_override: DeliveryMode | ModeSettings | None = None,
        handoff_actions: HandOffActions | None = None,
        notifications: Notifications | None = None,
        alerts: OperatorAlerts | None = None,
        history: HistoryReader | None = None,
        suggestions: SuggestionStore | None = None,
        quick_replies: QuickReplies | None = None,
        answer_uses: Callable[[Sequence[str]], None] | None = None,
        sees_person_replies: bool = False,
        lease_ttl: timedelta = timedelta(seconds=120),
        lease_wait: float = 10.0,
        lease_poll: float = 0.05,
        classifier_attempts: int = 3,
        backoff: tuple[float, ...] = (0.5, 2.0),
        sleep: Callable[[float], object] = time.sleep,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        handlers.validate(config)
        if config.history.enabled and history is None:
            raise ConfigError(
                ["history.turns is set, but this channel gave the pipeline no history reader"]
            )
        policy = config.delivery
        self._attempts = classifier_attempts
        self._backoff = backoff
        # A message keeps the parts it started under, so a settings change
        # mid-message cannot give it a classifier from one version and a
        # handler from another.
        self._pinned = threading.local()
        self._store = store
        self._notifier = notifier
        self._audit = audit
        self._guards = tuple(guards) if guards is not None else default_guards()
        self._actions = handoff_actions if handoff_actions is not None else NoHandOffActions()
        self._sees_person_replies = sees_person_replies
        self._quick = quick_replies
        self._answer_uses = answer_uses
        if lease_ttl <= timedelta(0) or lease_wait < 0 or lease_poll <= 0:
            raise ValueError("lease_ttl and lease_poll must be positive, lease_wait not negative")
        self._lease_ttl = lease_ttl
        self._lease_wait = lease_wait
        self._lease_poll = lease_poll
        self._sleep = sleep
        self._clock = clock
        override = (
            ModeSettings(mode=mode_override)
            if isinstance(mode_override, DeliveryMode)
            else mode_override or ModeSettings()
        )
        modes = DeliveryModes(client=policy.modes, override=override)
        self._sink = sink
        self._own_caps = caps is None
        self._live = _Parts(
            config=config,
            classifier=classifier,
            retrying=RetryingClassifier(
                classifier, attempts=classifier_attempts, backoff=backoff, sleep=sleep
            ),
            handlers=handlers,
            notifications=notifications,
            alerts=alerts,
            history=history,
            modes=modes,
            suggestions=suggestions,
            delivery=Delivery(
                sink,
                # For a delivery with no message to choose by; each message's own
                # mode is given to every delivery made for it.
                mode=modes.resolve().mode,
                caps=caps if caps is not None else self._store_caps(policy),
            ),
        )

    def _store_caps(self, policy: DeliveryPolicy) -> StoreSendCaps:
        return StoreSendCaps(
            self._store,
            daily_cap=policy.daily_send_cap,
            per_sender_cap=policy.per_sender_daily_cap,
            timezone=policy.zone,
            clock=self._clock,
        )

    @property
    def _active(self) -> _Parts:
        return getattr(self._pinned, "parts", None) or self._live

    @property
    def _config(self) -> ClientConfig:
        return self._active.config

    @property
    def _classifier(self) -> TriageClassifier:
        return self._active.classifier

    @property
    def _retrying(self) -> RetryingClassifier:
        return self._active.retrying

    @property
    def _handlers(self) -> HandlerRegistry:
        return self._active.handlers

    @property
    def _notifications(self) -> Notifications | None:
        return self._active.notifications

    @property
    def _alerts(self) -> OperatorAlerts | None:
        return self._active.alerts

    @property
    def _history(self) -> HistoryReader | None:
        return self._active.history

    @property
    def _modes(self) -> DeliveryModes:
        return self._active.modes

    @property
    def _delivery(self) -> Delivery:
        return self._active.delivery

    @property
    def config(self) -> ClientConfig:
        """The settings this pipeline is running under now."""
        return self._live.config

    def reload(
        self,
        *,
        config: ClientConfig,
        classifier: TriageClassifier,
        handlers: HandlerRegistry,
        notifications: Notifications | None,
        alerts: OperatorAlerts | None,
        history: HistoryReader | None,
        suggestions: SuggestionStore | None,
    ) -> None:
        """Run under new settings from the next message on, with nothing else touched.

        Replaced: the settings, the classifier and its prompt, the handlers, the
        notifications, the operator alerts, the history reader and the suggestion store (``None``
        counts nothing and keeps no hand-off code); the delivery
        modes the client sets and the languages sent without review. Kept: the
        store, the guards, the conversation leases, the send caps' counts and
        the hand-off actions. A message already being handled finishes under
        the settings it started with. Raises (and changes nothing) when the new
        parts do not fit the new settings.
        """
        handlers.validate(config)
        if config.history.enabled and history is None:
            raise ConfigError(
                ["history.turns is set, but this channel gave the pipeline no history reader"]
            )
        policy = config.delivery
        modes = DeliveryModes(client=policy.modes, override=self._live.modes.override)
        caps = self._live.delivery.caps
        if self._own_caps:
            caps = self._store_caps(policy)
        elif isinstance(caps, InMemorySendCaps):
            caps.retune(policy)
        parts = _Parts(
            config=config,
            classifier=classifier,
            retrying=RetryingClassifier(
                classifier, attempts=self._attempts, backoff=self._backoff, sleep=self._sleep
            ),
            handlers=handlers,
            notifications=notifications,
            alerts=alerts,
            history=history,
            modes=modes,
            suggestions=suggestions,
            delivery=Delivery(
                self._sink,
                mode=modes.resolve().mode,
                caps=caps,
            ),
        )
        self._live = parts

    @property
    def quick_replies(self) -> QuickReplies | None:
        """The quick replies this pipeline answers from, or None when it has none."""
        return self._quick

    @property
    def drafts(self) -> DraftReview:
        """Held drafts in this pipeline's store, released through this pipeline's delivery."""
        return DraftReview(self._store, self._delivery, self._modes)

    @property
    def modes(self) -> DeliveryModes:
        """The delivery modes this pipeline delivers under, the runtime layer first."""
        return self._modes

    def mode_for(self, channel_kind: str = "", inbox: str = "") -> ModeChoice:
        """The mode a message from ``inbox`` of ``channel_kind`` is delivered under, and why."""
        return self._modes.resolve(channel_kind, inbox)

    def try_message(self, text: str, *, channel_kind: str = "", inbox: str = "") -> Trial:
        """Run ``text`` through every step as a dry run, and say what would happen.

        Nothing is sent, stored or audited and nobody is told, so a trial never
        reads or writes a conversation, takes a lease, counts toward a send cap
        or touches the sender-flood guard (the one guard that remembers
        senders). It reads no earlier messages either: a typed message has
        none. The triage and answer calls to the model are real.

        A hand-off in the trial is the answer to "what would a person get":
        nobody is brought in. ``channel_kind`` and ``inbox`` choose the
        delivery mode the trial runs under, as they do for a real message.
        """
        with self._pin():
            return self._try_message(text, channel_kind=channel_kind, inbox=inbox)

    def draft_on_demand(
        self, conversation_id: int, *, channel_kind: str = "", inbox: str = ""
    ) -> OnDemandResult:
        """Write a held draft for the visitor's latest message because a person asked.

        See :mod:`inbox_core.on_demand`. The caller says who may ask; this refuses, with
        :class:`inbox_core.on_demand.DraftRefusedError`, under an ``off`` mode for the
        conversation's inbox and while the conversation's lease is taken by a message.
        Nothing is sent, and no person is told: the one who asked is looking at the draft.
        """
        with self._pin():
            choice = self.mode_for(channel_kind, inbox)
            if choice.mode is DeliveryMode.OFF:
                raise DraftRefusedError("delivery is off for this inbox")
            owner = secrets.token_hex(8)
            if not self._acquire(conversation_id, owner):
                raise DraftRefusedError(
                    "the assistant is working on this conversation; try again in a moment"
                )
            try:
                return draft_reply(
                    store=self._store,
                    config=self._config,
                    handlers=self._handlers,
                    conversation_id=conversation_id,
                    with_history=lambda message: self._history_for_draft(message, choice),
                    public_links=with_public_links,
                    channel_kind=channel_kind,
                    inbox=inbox,
                )
            finally:
                self._store.release_lease(conversation_id, owner)

    def _history_for_draft(self, message: IncomingMessage, choice: ModeChoice) -> IncomingMessage:
        try:
            return self._with_history(message, _Draft(message, choice))
        except _HistoryUnavailable:
            raise DraftRefusedError("the conversation so far could not be read") from None

    def _pin(self) -> _Pin:
        return _Pin(self)

    def _try_message(self, text: str, *, channel_kind: str = "", inbox: str = "") -> Trial:
        """The steps of :meth:`try_message`."""
        choice = self.mode_for(channel_kind, inbox)
        message = IncomingMessage(
            channel="trial",
            thread_key="trial",
            provider_message_id="trial",
            sender_key="trial",
            sender_address="trial",
            text=text,
            channel_kind=channel_kind,
            inbox=inbox,
        )
        stateless = tuple(g for g in self._guards if not isinstance(g, SenderFloodGuard))
        guarded = run_guards(stateless, message)
        if guarded is not None:
            outcome: TrialOutcome = "would_drop" if guarded.action == "drop" else "would_hand_off"
            return Trial(
                outcome=outcome,
                mode=choice.mode.value,
                mode_from=choice.source,
                guard=guarded.guard,
                reason=guarded.reason,
            )

        asked = identity_question(message.text)
        if asked is not None:
            route, why = choose_route(choice.mode, fixed_text=True)
            return Trial(
                outcome="would_send" if route is Route.SEND else "would_hand_off",
                mode=choice.mode.value,
                mode_from=choice.source,
                identity_answer=True,
                category=IDENTITY,
                language=asked,
                classifier=IDENTITY,
                tier="auto_answer",
                handler=IDENTITY,
                reply=self._config.identity_text(asked) if route is Route.SEND else "",
                reason=why,
            )

        if self._quick is not None:
            # No conversation: a trial has no menu offered before it, so a bare number never
            # matches. With no inbox chosen it is a website visitor, so a greeting gets its menu.
            channel_kind = message.channel_kind or "web_widget"
            matched = self._quick.match(
                replace(message, channel_kind=channel_kind), self._config, 0
            )
            if matched is not None:
                return self._try_quick(matched, choice, channel_kind)

        try:
            found = self._retrying.classify(message)
            decision = decide(found, self._config.triage)
            model_asked = True
        except TriageUnavailable:
            decision = self._fallback(classifier=UNAVAILABLE)
            model_asked = False
        triaged = Trial(
            outcome="would_hand_off",
            mode=choice.mode.value,
            mode_from=choice.source,
            category=decision.category,
            language=decision.language,
            confidence=round(float(decision.confidence), 4) if model_asked else None,
            classifier=decision.classifier,
            tier=decision.tier,
            model_asked=model_asked,
            unsure=model_asked and self._decided_by_doubt(decision),
            follow_up=tuple(
                name
                for name, on in (
                    ("says_unhelpful", decision.says_unhelpful),
                    ("repeats_question", decision.repeats_question),
                )
                if on
            ),
            signals=tuple(
                name
                for name, on in (
                    ("expected_asks_for_human", decision.asks_for_human),
                    ("expected_mentions_money", decision.mentions_money_or_commitment),
                    ("expected_asks_listed_price", decision.asks_listed_price),
                    ("expected_asks_published_money", decision.asks_published_money),
                    ("expected_says_unhelpful", decision.says_unhelpful),
                    ("expected_repeats_question", decision.repeats_question),
                )
                if on
            ),
        )
        if decision.tier == "skip":
            return replace(triaged, outcome="would_skip")
        if decision.tier != "auto_answer":
            reason = (
                escalation_reason(decision.signals(), self._config.triage)
                if model_asked
                else "classifier unavailable"
            )
            return replace(triaged, reason=reason)
        return self._try_answer(message, decision, choice, triaged)

    def _decided_by_doubt(self, decision: TriageDecision) -> bool:
        """Whether the model's low confidence alone gave the tier: full confidence gives another."""
        sure = replace(decision.signals(), confidence=1.0)
        return derive_tier(sure, self._config.triage) != decision.tier

    def _try_quick(self, matched: Match, choice: ModeChoice, channel_kind: str) -> Trial:
        """A trial of a quick reply: its fixed text or a hand-off, and the menu sent with it."""
        quick = self._quick
        assert quick is not None  # noqa: S101 - narrowing for the type checker
        config = self._config
        plan = quick.plan(matched, config)
        tag = matched.button.id if matched.button else "welcome"
        base = Trial(
            outcome="would_hand_off",
            mode=choice.mode.value,
            mode_from=choice.source,
            category=QUICK_REPLY,
            language=plan.language,
            classifier=QUICK_REPLY,
            tier="needs_admin" if plan.hand_off else "auto_answer",
            handler=QUICK_REPLY,
            tags=(f"{QUICK_REPLY}:{tag}",),
            quick_reply=tag,
            quick_entry=plan.entry.id if plan.entry else "",
        )
        if plan.hand_off:
            return replace(base, reason="the visitor chose to talk to a person")
        if plan.text is None and not config.triage.answers_language(plan.language):
            return replace(base, reason=f"language {plan.language} is handled by a person")
        # The entry's own reply is fixed text; the model's answer from the entry is held in
        # draft mode, like any other model answer.
        route, why = choose_route(choice.mode, fixed_text=plan.text is not None)
        if route is Route.NONE:
            return replace(base, reason=why)
        text, _, shown = quick.compose(plan, plan.text or "", config, channel_kind)
        default = config.triage.default_language
        menu = tuple(button.label(plan.language, default) for button in shown)
        sent = route is Route.SEND
        # As in an answer trial, the line a first automatic reply carries; a trial has no
        # conversation to say whether it is due.
        disclosure = (config.disclosure_text(plan.language) or "") if sent else ""
        if plan.text is None:
            return replace(
                base,
                outcome="would_send" if sent else "would_hold",
                menu=menu,
                disclosure=disclosure,
                held_because="" if sent else why,
                reason=f"entry {base.quick_entry} has no reply in {plan.language}; "
                "the model would answer from that entry alone",
            )
        return replace(base, outcome="would_send", reply=text, menu=menu, disclosure=disclosure)

    def _try_answer(
        self,
        message: IncomingMessage,
        decision: TriageDecision,
        choice: ModeChoice,
        triaged: Trial,
    ) -> Trial:
        """The answer step of a trial: the handler, the reply checks and where it would go."""
        config = self._config
        if choice.mode is DeliveryMode.OFF:
            return replace(triaged, reason="delivery is off")
        handler = self._handlers.for_category(decision.category)
        try:
            result = handler.handle(HandlerRequest(message, decision, config))
        except Exception as exc:
            logger.warning("trial: handler %s failed: %s", handler.name, type(exc).__name__)
            return replace(
                triaged,
                handler=handler.name,
                reason=f"handler {handler.name} failed ({type(exc).__name__})",
            )
        knowledge = tuple(
            TrialEntry(entry.id, entry.score, entry.used) for entry in result.retrieved
        ) or tuple(TrialEntry(source.id, None, True) for source in result.sources)
        answered = replace(triaged, handler=handler.name, knowledge=knowledge, tags=result.tags)
        if result.outcome == "hand_off":
            return replace(answered, reason=result.reason)
        checks = check_reply(result.signed_text, result.sources, decision, config)
        answered = replace(answered, checks=checks.outcomes)
        if checks.payments.unstated:
            return replace(
                answered,
                tier="needs_executive",
                tags=(*result.tags, "payment:unstated"),
                reason=UNSTATED_PAYMENT,
            )
        if checks.prices.unstated:
            return replace(
                answered,
                tier="needs_executive",
                tags=(*result.tags, "price:unstated"),
                reason=UNSTATED_PRICE,
            )
        text = result.signed_text
        if config.delivery.show_sources:
            text = with_public_links(text, result.sources, config.links_label(decision.language))
        route, why = choose_route(
            choice.mode,
            requires_approval=result.requires_approval,
            approval_reason=HANDLER_APPROVAL,
        )
        # Only a sent reply carries the disclosure line, and whether it opens
        # that reply depends on the conversation, which a trial does not have;
        # it is shown as the line a first automatic reply carries.
        return replace(
            answered,
            outcome="would_send" if route is Route.SEND else "would_hold",
            reply=text,
            disclosure=(config.disclosure_text(decision.language) or "")
            if route is Route.SEND
            else "",
            held_because=why if route is Route.HOLD else "",
        )

    def process(self, message: IncomingMessage) -> AuditRecord:
        """Take one message through every step. Always returns its audit record.

        The whole message is handled under the settings that were live when it
        began, even if :meth:`reload` runs meanwhile.
        """
        with self._pin():
            return self._process(message)

    def _process(self, message: IncomingMessage) -> AuditRecord:
        """The steps of :meth:`process`."""
        draft = _Draft(message, self.mode_for(message.channel_kind, message.inbox))
        try:
            self._run(message, draft)
        except _Incomplete as exc:
            draft.decision = "incomplete"
            draft.reason = exc.reason
            logger.error("message %s: %s", message.provider_message_id, exc.reason)
        except Exception as exc:
            draft.decision = "incomplete"
            draft.reason = f"internal error ({type(exc).__name__})"
            logger.error(
                "message %s: internal error %s",
                message.provider_message_id,
                type(exc).__name__,
                extra={"message_id": message.provider_message_id, "decision": "incomplete"},
            )
            report_bug(exc, self._alerts)
            self._try_notify(message, draft)

        record = draft.freeze(self._clock())
        try:
            self._audit.emit(record)
        except Exception as exc:
            logger.error(
                "audit sink failed for %s: %s", message.provider_message_id, type(exc).__name__
            )
            report_bug(exc, self._alerts)
        logger.info(
            "message %s on %s: %s",
            message.provider_message_id,
            message.channel,
            record.decision,
            extra={"message_id": message.provider_message_id, "decision": record.decision},
        )
        return record

    def _run(self, message: IncomingMessage, draft: _Draft) -> None:
        store = self._store
        if store.is_handled(message.channel, message.provider_message_id):
            draft.decision = "duplicate"
            return

        conversation = store.conversation_for(
            message.channel, message.thread_key, message.sender_key
        )
        draft.conversation_id = conversation.id
        owner = secrets.token_hex(8)
        if not self._acquire(conversation.id, owner):
            draft.decision = "busy"
            draft.reason = "another worker is processing this conversation"
            return
        draft.lease_owner = owner
        try:
            self._run_leased(message, conversation.id, draft)
        finally:
            store.release_lease(conversation.id, owner)

    def _acquire(self, conversation_id: int, owner: str) -> bool:
        waited = 0.0
        while True:
            if self._store.acquire_lease(conversation_id, owner, ttl=self._lease_ttl):
                return True
            if waited >= self._lease_wait:
                return False
            self._sleep(self._lease_poll)
            waited += self._lease_poll

    def _run_leased(self, message: IncomingMessage, conversation_id: int, draft: _Draft) -> None:
        store = self._store
        # Re-read under the lease: another worker may have finished this very
        # message, or answered in this conversation, while we waited.
        if store.is_handled(message.channel, message.provider_message_id):
            draft.decision = "duplicate"
            return
        conversation = store.get_conversation(conversation_id)
        if conversation is None:
            raise LookupError("conversation vanished")
        row = store.record_inbound(conversation.id, message)

        if conversation.status != "bot":
            if not self._may_step_back_in(conversation, row):
                store.mark_handled(row.id, "left_for_person")
                draft.decision = "left_for_person"
                draft.reason = "a person owns this conversation"
                return
            draft.reengaged_after = self._config.delivery.reengage_after_hours
        draft.disclosure_due = self._disclosure_due(conversation, row)

        try:
            self._decide_and_act(message, conversation, row, draft)
        except _PersonTookOver:
            store.mark_handled(row.id, "left_for_person")
            draft.decision = "left_for_person"
            draft.reason = "a person replied while this message was processed"
            draft.delivery = ""

    def _may_step_back_in(self, conversation: Conversation, row: StoredMessage) -> bool:
        """Whether nobody has answered this hand-off for the client's quiet period.

        Both times are the store's: when the conversation was paused, and when
        this message was first recorded, so a retry decides the same way.
        """
        hours = self._config.delivery.reengage_after_hours
        if not self._sees_person_replies or hours <= 0:
            return False
        if conversation.status != "paused_handoff":
            return False
        quiet = as_naive_utc(row.created_at) - as_naive_utc(conversation.updated_at)
        return quiet >= timedelta(hours=hours)

    def _disclosure_due(self, conversation: Conversation, row: StoredMessage) -> bool:
        """Whether this message's reply starts a stretch of automatic replies.

        Read from the conversation's rows before this message, so a retry
        decides the same way. Hand-offs are read from the inbound rows' order;
        a person handing the conversation back, and a person sending a draft,
        only leave the store's timestamps, compared strictly so a tie never
        counts.
        """
        policy = self._config.delivery
        if not policy.disclosure:
            return False
        rows = self._store.messages_in(conversation.id)
        if any(m.reply_to_id == row.id and m.action in ("sent", "pending", "failed") for m in rows):
            return False  # an earlier attempt at this message may already have said it
        earlier = [m for m in rows if m.id != row.id and m.reply_to_id != row.id]
        automatic = [
            m
            for m in earlier
            if m.direction == "outbound" and m.action == "sent" and m.review_outcome is None
        ]
        if not automatic:
            return True
        last = max(automatic, key=lambda m: m.id)
        last_at = as_naive_utc(last.created_at)
        since = last.reply_to_id or last.id
        if any(
            m.direction == "inbound" and m.id >= since and m.action in PERSON_HAS_IT
            for m in earlier
        ):
            return True
        if as_naive_utc(conversation.updated_at) > last_at:
            return True
        if any(
            m.review_outcome in SENT_BY_A_PERSON
            and m.reviewed_at is not None
            and as_naive_utc(m.reviewed_at) > last_at
            for m in earlier
        ):
            return True
        hours = policy.disclosure_after_hours
        return hours > 0 and as_naive_utc(row.created_at) - last_at >= timedelta(hours=hours)

    def _preface(self, reply: OutboundReply, draft: _Draft) -> str:
        """The disclosure line to put before ``reply`` if it is sent, or nothing."""
        if not draft.disclosure_due or reply.kind == IDENTITY:
            return ""
        return self._config.disclosure_text(reply.language) or ""

    def _decide_and_act(
        self,
        message: IncomingMessage,
        conversation: Conversation,
        row: StoredMessage,
        draft: _Draft,
    ) -> None:
        store = self._store
        guarded = run_guards(self._guards, message)
        if guarded is not None:
            draft.guard = guarded.guard
            draft.reason = guarded.reason
            if guarded.action == "drop":
                store.mark_handled(row.id, "dropped")
                draft.decision = "dropped"
                return
            unclassified = self._fallback(classifier="")
            draft.take(unclassified)
            draft.quiet = guarded.quiet
            self._hand_off(message, conversation, row, unclassified, draft)
            return

        asked = identity_question(message.text)
        if asked is not None:
            reason = self._answer_identity(message, conversation, row, asked, draft)
            if reason is None:
                return
            draft.reason = reason
            self._hand_off(message, conversation, row, self._identity_decision(asked), draft)
            return

        if self._quick is not None:
            found = self._quick.match(message, self._config, conversation.id)
            if found is not None:
                self._quick_reply(message, conversation, row, found, draft)
                return

        try:
            message = self._with_history(message, draft)
        except _HistoryUnavailable:
            unread = self._fallback(classifier="")
            draft.take(unread)
            draft.tags = (HISTORY_UNAVAILABLE,)
            draft.reason = HISTORY_UNAVAILABLE_REASON
            self._hand_off(message, conversation, row, unread, draft)
            return

        decision, shadow = self._triage(message, draft)
        store.record_triage(row.id, decision, shadow)
        draft.take(decision)

        if decision.tier == "skip":
            if message.channel_kind == "email" and is_security_notice(message.subject):
                draft.reason = f"{SECURITY_NOTICE}; triaged {decision.category}"
                # The fallback category, as for a guard's hand-off: the skipped
                # one would label the conversation as closed machine mail.
                notice = replace(
                    decision,
                    category=self._config.triage.fallback_category,
                    tier="needs_admin",
                )
                draft.take(notice)
                draft.quiet = True
                self._hand_off(message, conversation, row, notice, draft)
                return
            store.mark_handled(row.id, "skipped")
            draft.decision = "skipped"
            return

        if decision.tier == "auto_answer":
            reason = self._answer(message, conversation, row, decision, draft)
            if reason is None:
                return
            draft.reason = reason
            if draft.escalate_to is not None:
                decision = decision.with_tier(draft.escalate_to)
                draft.tier = decision.tier
        elif decision.classifier == UNAVAILABLE:
            draft.reason = "classifier unavailable"
        else:
            draft.reason = escalation_reason(decision.signals(), self._config.triage)
            draft.row = deciding_row(decision.signals(), self._config.triage)
        self._hand_off(message, conversation, row, decision, draft)

    def _with_history(self, message: IncomingMessage, draft: _Draft) -> IncomingMessage:
        """``message`` with the conversation so far, bounded; unchanged for a client with none.

        The service's own fixed texts (the holding message, the still-waiting
        note, the identity answer) are not turns: a hand-off is not an answer
        that missed, and counting it would hand off a visitor who writes again
        after one nobody answered.

        Any failure of the reader, whatever it raises, is the same answer: the
        message cannot be answered blind. Only the exception's type name is
        logged, since a reader's error can carry what it read.
        """
        policy = self._config.history
        if self._history is None or not policy.enabled:
            return message
        try:
            found = self._history.earlier(message)
        except Exception as exc:
            logger.warning(
                "message %s: history unavailable (%s)",
                message.provider_message_id,
                type(exc).__name__,
            )
            raise _HistoryUnavailable from None
        # The whole message, not a part of it: a client's short fixed text such
        # as "Thank you." must not hide a real answer that ends with it.
        # Delivery puts the disclosure line, a blank line, then the text.
        fixed = {" ".join(text.split()) for text in self._config.fixed_reply_texts()}
        if self._quick is not None:
            fixed |= self._quick.fixed_texts(self._config)
        lines = [
            " ".join(self._config.with_agent_name(line).split())
            for line in self._config.delivery.disclosure.values()
        ]
        fixed |= {f"{line} {text}" for line in lines if line for text in set(fixed)}
        answers = [
            turn
            for turn in found
            if turn.role != "assistant" or " ".join(self._plain(turn.text).split()) not in fixed
        ]
        turns = bound_turns(answers, limit=policy.turns, max_chars=policy.max_chars)
        draft.history_turns = len(turns)
        draft.history_answers = sum(1 for turn in turns if turn.role == "assistant")
        return replace(message, history=turns)

    def _plain(self, text: str) -> str:
        """``text`` without the numbered menu a quick reply may have added."""
        return text if self._quick is None else self._quick.without_menu(text)

    @staticmethod
    def _identity_decision(language: str) -> TriageDecision:
        """The decision recorded for an identity question: no classifier was asked."""
        return TriageDecision(
            category=IDENTITY,
            language=language,
            confidence=1.0,
            asks_for_human=False,
            mentions_money_or_commitment=False,
            classifier=IDENTITY,
            tier="auto_answer",
        )

    def _answer_identity(
        self,
        message: IncomingMessage,
        conversation: Conversation,
        row: StoredMessage,
        language: str,
        draft: _Draft,
    ) -> str | None:
        """Send the fixed identity answer, or return why a person must answer instead.

        Fixed text, so neither bounded by the per-conversation reply cap nor
        counted toward it (``UNCOUNTED_KINDS``): the send caps and the flood
        guard bound it, as they bound the holding message.
        """
        decision = self._identity_decision(language)
        draft.take(decision)
        draft.handler = IDENTITY
        draft.tags = (f"{IDENTITY}:{language}",)
        reply = OutboundReply(
            thread_key=message.thread_key,
            in_reply_to=message.provider_message_id,
            to_address=message.sender_address,
            text=self._config.identity_text(language),
            language=language,
            kind=IDENTITY,
        )
        try:
            delivered = self._deliver_once(conversation, row, reply, draft, fixed_text=True)
        except _Unfinished:
            return "an earlier delivery attempt did not finish"
        except (_PersonTookOver, _Incomplete):
            raise
        except Exception as exc:
            logger.warning(
                "delivery failed for %s: %s", message.provider_message_id, type(exc).__name__
            )
            report_bug(exc, self._alerts)
            return f"delivery failed ({type(exc).__name__})"
        if delivered.action == "none":
            return delivered.held_because or "delivery is off"
        self._delivered(message, row, decision, delivered, draft)
        return None

    @staticmethod
    def _quick_decision(language: str, *, hand_off: bool) -> TriageDecision:
        """The decision recorded for a quick reply: no classifier was asked, the tier is code's."""
        return TriageDecision(
            category=QUICK_REPLY,
            language=language,
            confidence=1.0,
            asks_for_human=hand_off,
            mentions_money_or_commitment=False,
            classifier=QUICK_REPLY,
            tier="needs_admin" if hand_off else "auto_answer",
        )

    def _quick_reply(
        self,
        message: IncomingMessage,
        conversation: Conversation,
        row: StoredMessage,
        found: Match,
        draft: _Draft,
    ) -> None:
        """Answer a quick reply, or hand off: "Talk to a person", or a reply that cannot go out.

        The audit record names the handler and the button, never the visitor's words.
        """
        quick = self._quick
        assert quick is not None  # noqa: S101 - narrowing for the type checker
        plan = quick.plan(found, self._config)
        decision = self._quick_decision(plan.language, hand_off=plan.hand_off)
        draft.take(decision)
        draft.handler = QUICK_REPLY
        draft.tags = (f"{QUICK_REPLY}:{found.button.id if found.button else 'welcome'}",)
        if plan.hand_off:
            draft.reason = "the visitor chose to talk to a person"
            draft.row = "rule:person"
            self._hand_off(message, conversation, row, decision, draft)
            return
        reason: str | None
        if plan.text is None and not self._config.triage.answers_language(plan.language):
            # The model would write this answer, and a person answers this language.
            reason = f"language {plan.language} is handled by a person"
        elif plan.text is None:
            reason = self._answer_from_entry(message, conversation, row, plan, decision, draft)
        else:
            reason = self._send_quick(message, conversation, row, plan, decision, draft)
        if reason is None:
            return
        draft.reason = reason
        handed = decision.with_tier(draft.escalate_to or "needs_admin")
        draft.take(handed)
        self._hand_off(message, conversation, row, handed, draft)

    def _send_quick(
        self,
        message: IncomingMessage,
        conversation: Conversation,
        row: StoredMessage,
        plan: Plan,
        decision: TriageDecision,
        draft: _Draft,
    ) -> str | None:
        """Send the entry's own reply, or the welcome text, as fixed text; why not, if not.

        Fixed text, so not bounded by the per-conversation reply cap: the send caps and the
        flood guard bound it, as they bound the identity answer.
        """
        quick = self._quick
        assert quick is not None  # noqa: S101
        assert plan.text is not None  # noqa: S101
        text, buttons, offered = quick.compose(plan, plan.text, self._config, message.channel_kind)
        if plan.entry is not None:
            draft.sources = (plan.entry.id,)
            draft.cited = (Source(plan.entry.id, plan.entry.title, 1.0, plan.entry.url, "", True),)
        reply = OutboundReply(
            thread_key=message.thread_key,
            in_reply_to=message.provider_message_id,
            to_address=message.sender_address,
            text=text,
            language=plan.language,
            kind=QUICK_WELCOME_KIND if plan.match.kind == "greeting" else QUICK_REPLY_KIND,
            sources=draft.sources,
            extension=buttons,
        )
        try:
            delivered = self._deliver_once(conversation, row, reply, draft, fixed_text=True)
        except _Unfinished:
            return "an earlier delivery attempt did not finish"
        except (_PersonTookOver, _Incomplete):
            raise
        except Exception as exc:
            logger.warning(
                "delivery failed for %s: %s", message.provider_message_id, type(exc).__name__
            )
            report_bug(exc, self._alerts)
            return f"delivery failed ({type(exc).__name__})"
        if delivered.action == "none":
            return delivered.held_because or "delivery is off"
        self._keep_offer(delivered, conversation, plan, offered)
        self._delivered(message, row, decision, delivered, draft)
        return None

    def _answer_from_entry(
        self,
        message: IncomingMessage,
        conversation: Conversation,
        row: StoredMessage,
        plan: Plan,
        decision: TriageDecision,
        draft: _Draft,
    ) -> str | None:
        """Answer from the one entry with the model, for a visitor whose language has no reply."""
        quick = self._quick
        assert quick is not None  # noqa: S101
        assert plan.entry is not None  # noqa: S101
        handler = quick.one_entry_handler(plan.entry)
        if handler is None:
            return "no model to answer a quick reply from its entry"
        # A tapped number or phrase is no question: the model is asked the button's own words.
        button = plan.match.button
        asked = message
        if button is not None:
            words = button.label(plan.language, self._config.triage.default_language)
            asked = replace(message, text=words)
        return self._answer(asked, conversation, row, decision, draft, handler=handler, plan=plan)

    def _keep_offer(
        self,
        delivered: DeliveryResult,
        conversation: Conversation,
        plan: Plan,
        offered: Sequence[QuickButton],
    ) -> None:
        """Remember the menu a sent reply carried, so a tap on it can be answered.

        Best effort: a store that cannot keep it costs one menu that cannot be tapped, never
        the reply that went out.
        """
        quick = self._quick
        if quick is None or delivered.action != "sent":
            return
        try:
            quick.keep(delivered.provider_ref, conversation.id, plan, offered, self._config)
        except Exception as exc:
            logger.warning("quick reply menu not kept (%s)", type(exc).__name__)
            report_bug(exc, self._alerts)

    def _fallback(self, *, classifier: str) -> TriageDecision:
        policy = self._config.triage
        return TriageDecision(
            category=policy.fallback_category,
            language="other",
            confidence=0.0,
            asks_for_human=False,
            mentions_money_or_commitment=False,
            classifier=classifier,
            tier="needs_admin",
        )

    def _triage(
        self, message: IncomingMessage, draft: _Draft
    ) -> tuple[TriageDecision, TriageSignals | None]:
        try:
            found = self._retrying.classify(message)
        except TriageUnavailable as exc:
            logger.warning("message %s: %s", message.provider_message_id, type(exc).__name__)
            self._alert_model_unavailable(message, exc, draft)
            return self._fallback(classifier=UNAVAILABLE), None
        shadow = getattr(self._classifier, "last_shadow", None)
        return decide(found, self._config.triage), shadow

    def _alert_model_unavailable(
        self, message: IncomingMessage, error: TriageUnavailable, draft: _Draft
    ) -> None:
        """Tell the operator the model failed, once a day; never changes the message's outcome."""
        if self._alerts is None:
            return
        kind = model_failure_kind(error)
        try:
            outcome = self._alerts.model_unavailable(error)
        except Exception as exc:
            logger.warning(
                "message %s: %s alert failed: %s",
                message.provider_message_id,
                kind,
                type(exc).__name__,
            )
            draft.notifications.append(f"{kind}:failed")
            return
        if outcome == "sent":
            draft.notifications.append(f"{kind}:sent")

    def _answer(
        self,
        message: IncomingMessage,
        conversation: Conversation,
        row: StoredMessage,
        decision: TriageDecision,
        draft: _Draft,
        *,
        handler: Handler | None = None,
        plan: Plan | None = None,
    ) -> str | None:
        """Answer the message, or return why a person must instead.

        ``handler`` replaces the category's own, and ``plan`` is a quick reply's menu to send
        with the answer.
        """
        if draft.mode is DeliveryMode.OFF:
            return "delivery is off"
        cap = self._config.delivery.max_bot_replies_per_conversation
        draft.bot_replies = conversation.bot_reply_count
        draft.reply_cap = cap
        # A retry of this same message resumes its own earlier reply (which
        # _deliver_once reports rather than repeats), so that reply must not
        # count against the cap it already passed.
        resuming = any(m.kind not in FIXED_KINDS for m in self._store.outbound_for(row.id))
        if conversation.bot_reply_count >= cap and not resuming:
            return f"bot reply cap reached ({cap} per conversation)"

        # A quick reply's own tag, set before the model was asked, stays on the record.
        kept_tags = draft.tags
        handler = handler or self._handlers.for_category(decision.category)
        draft.handler = handler.name
        try:
            result = handler.handle(HandlerRequest(message, decision, self._config))
        except Exception as exc:
            logger.warning(
                "handler %s failed for %s: %s",
                handler.name,
                message.provider_message_id,
                type(exc).__name__,
                extra={"message_id": message.provider_message_id},
            )
            report_bug(exc, self._alerts)
            return f"handler {handler.name} failed ({type(exc).__name__})"
        draft.tags = (*kept_tags, *result.tags)
        draft.retrieved = result.retrieved
        if result.outcome == "hand_off":
            draft.reason_code = result.code
            if result.code in MISSING_KNOWLEDGE_CODES:
                draft.row = "rule:unsure"  # the first Who answers row: no answer, or not sure
            return result.reason

        # The invented-price check runs for every client, whatever its price
        # setting (an owner decision; see docs/design.md, "Prices").
        # The sign-off is part of what the sender reads, so it is checked with the reply.
        text = result.signed_text
        checks = check_reply(text, result.sources, decision, self._config)
        draft.checks = checks.outcomes
        # Payment details first, for every client: an invented account number
        # is money lost, so it never reaches the sender (docs/design.md, "Prices").
        if checks.payments.unstated:
            draft.tags = (*kept_tags, *result.tags, "payment:unstated")
            draft.escalate_to = "needs_executive"
            draft.row = "rule:money"  # an invented figure is a money matter, whatever the topic
            return UNSTATED_PAYMENT
        if checks.prices.unstated:
            draft.tags = (*kept_tags, *result.tags, "price:unstated")
            draft.escalate_to = "needs_executive"
            draft.row = "rule:money"  # an invented figure is a money matter, whatever the topic
            return UNSTATED_PRICE
        tags = [*kept_tags, *result.tags]
        if checks.prices.states_prices:
            tags.append("price:stated")
        if checks.payments.gives_payment_details:
            tags.append("payment:stated")
        draft.tags = tuple(tags)
        if self._config.delivery.show_sources:
            text = with_public_links(
                text, result.sources, self._config.links_label(decision.language)
            )
        offered: Sequence[QuickButton] = ()
        buttons: MenuOffer | None = None
        if plan is not None and self._quick is not None:
            text, buttons, offered = self._quick.compose(
                plan, text, self._config, message.channel_kind
            )
        reply = OutboundReply(
            thread_key=message.thread_key,
            in_reply_to=message.provider_message_id,
            to_address=message.sender_address,
            text=text,
            language=decision.language,
            kind=result.kind,
            sources=tuple(source.id for source in result.sources),
            extension=buttons,
        )
        draft.sources = reply.sources
        draft.cited = result.sources
        try:
            delivered = self._deliver_once(
                conversation,
                row,
                reply,
                draft,
                requires_approval=result.requires_approval,
                approval_reason=HANDLER_APPROVAL,
            )
        except _Unfinished:
            return "an earlier delivery attempt did not finish"
        except (_PersonTookOver, _Incomplete):
            raise
        except Exception as exc:
            logger.warning(
                "delivery failed for %s: %s", message.provider_message_id, type(exc).__name__
            )
            report_bug(exc, self._alerts)
            return f"delivery failed ({type(exc).__name__})"

        if plan is not None:
            self._keep_offer(delivered, conversation, plan, offered)
        self._delivered(message, row, decision, delivered, draft)
        return None

    def _delivered(
        self,
        message: IncomingMessage,
        row: StoredMessage,
        decision: TriageDecision,
        delivered: DeliveryResult,
        draft: _Draft,
    ) -> None:
        """Record a reply that was sent or held, and tell whoever needs to know."""
        draft.delivery = delivered.action
        draft.held_because = delivered.held_because
        if delivered.action == "held":
            self._bring_in_a_person("review", message, decision.tier, delivered.held_because, draft)
        draft.decision = "answered" if delivered.action == "sent" else "answer_held"
        self._store.mark_handled(row.id, draft.decision)
        if delivered.action == "sent":
            self._note_sources(message, decision, draft)
        elif delivered.action == "held":
            self._notify("draft_held", message, decision.tier, delivered.held_because, draft)

    def _note_sources(
        self, message: IncomingMessage, decision: TriageDecision, draft: _Draft
    ) -> None:
        """A staff-only note of what a sent answer was based on. Best effort."""
        if not draft.sources and draft.reengaged_after is None:
            return
        request = HandOffRequest(
            purpose="answered",
            channel=message.channel,
            thread_key=message.thread_key,
            message_id=message.provider_message_id,
            conversation_id=draft.conversation_id,
            category=decision.category,
            tier=decision.tier,
            reason="",
            labels=(),
            note=handoff_note(
                "answered",
                category=decision.category,
                tier=decision.tier,
                reason="",
                sources=draft.sources,
                titles=draft.titles,
                reengaged_after=draft.reengaged_after,
                mode=draft.choice.describe(),
            ),
        )
        try:
            self._actions.add_internal_note(request)
        except Exception as exc:
            draft.handoff_failures.append("source_note")
            logger.warning(
                "source note failed for %s: %s", message.provider_message_id, type(exc).__name__
            )

    def _deliver_once(
        self,
        conversation: Conversation,
        row: StoredMessage,
        reply: OutboundReply,
        draft: _Draft,
        *,
        requires_approval: bool = False,
        approval_reason: str = HANDLER_APPROVAL,
        fixed_text: bool = False,
    ) -> DeliveryResult:
        """Deliver ``reply`` unless an earlier attempt for this message already did.

        The outbound row is written as ``pending`` before delivery. On a retry,
        a finished earlier attempt is reported instead of repeated, and an
        unfinished or failed one raises :class:`_Unfinished`: it may or may not
        have reached the public, and the safe reading is "do not send again".
        """
        self._ensure_bot_owns(conversation.id)
        earlier = [m for m in self._store.outbound_for(row.id) if m.kind == reply.kind]
        if earlier:
            last = earlier[-1]
            if last.action in ("pending", "failed"):
                raise _Unfinished
            if last.action == "sent":
                return DeliveryResult(Route.SEND, "sent", last.provider_ref, "")
            if last.action in ("held", "reviewing", "discarded", "expired"):
                return DeliveryResult(
                    Route.HOLD, "held", last.provider_ref, "held on an earlier attempt"
                )
            return DeliveryResult(Route.NONE, "none", None, "delivery is off")

        if draft.lease_owner and not self._store.renew_lease(
            conversation.id, draft.lease_owner, ttl=self._lease_ttl
        ):
            raise _Incomplete("lost the conversation lease before delivering")
        outbound = self._store.begin_outbound(
            conversation.id,
            reply_to_id=row.id,
            kind=reply.kind,
            language=reply.language,
            text=reply.text,
            sources=reply.sources,
        )
        preface = self._preface(reply, draft)
        # Either says the replies are automated: once sent, or perhaps sent,
        # no later delivery for this message says it again.
        says_it = bool(preface) or reply.kind == IDENTITY
        try:
            result = self._delivery.deliver(
                reply,
                sender_key=conversation.sender_key,
                requires_approval=requires_approval,
                approval_reason=approval_reason,
                fixed_text=fixed_text,
                preface=preface,
                mode=draft.mode,
                own_check=draft.message.own_check,
            )
        except Exception:
            self._store.finish_outbound(outbound.id, action="failed", provider_ref=None)
            if says_it:
                draft.disclosure_due = False
            raise
        if result.action == "sent" and says_it:
            draft.disclosure_due = False
        if result.prefaced:
            draft.disclosed = True
        self._store.finish_outbound(
            outbound.id,
            action=result.action,
            provider_ref=result.provider_ref,
            held_because=result.held_because,
        )
        if result.action == "sent" and reply.sources and self._answer_uses is not None:
            # Which answers a sent reply cited, for the list of answers nobody uses. Best effort:
            # a store that cannot keep it costs one count, never the reply.
            try:
                self._answer_uses(reply.sources)
            except Exception as exc:
                logger.warning("answer use not kept (%s)", type(exc).__name__)
                report_bug(exc, self._alerts)
        return result

    def _already_in_conversation(
        self, message: IncomingMessage, conversation: Conversation
    ) -> bool:
        """Whether an email is a reply to earlier mail, or in a thread a person answered.

        Only in an email inbox. A person's answer is known from Chatwoot's flag
        or from a draft a person sent; a reply typed in Gmail leaves neither,
        which is why In-Reply-To and References count on their own.
        """
        if message.channel_kind != "email":
            return False
        details = message.extension_as(EmailDetails)
        if details is not None and (details.in_reply_to or details.references):
            return True
        if message.person_replied:
            return True
        return any(
            m.review_outcome in SENT_BY_A_PERSON for m in self._store.messages_in(conversation.id)
        )

    def _hand_off(
        self,
        message: IncomingMessage,
        conversation: Conversation,
        row: StoredMessage,
        decision: TriageDecision,
        draft: _Draft,
    ) -> None:
        """Holding message, notification, pause, in that order; then handled.

        After stepping back in, the still-waiting note replaces the holding
        message, and the reason says why the assistant stepped in.
        """
        policy = self._config.triage
        language = (
            decision.language
            if decision.language in policy.languages
            else (policy.default_language)
        )
        kind = HOLDING_KIND
        text = self._config.holding_text(language)
        if draft.reengaged_after is not None:
            kind = STILL_WAITING_KIND
            text = self._config.still_waiting_text(language)
            draft.reason = (
                f"nobody replied within {draft.reengaged_after:g} hours of the hand-off; "
                f"{draft.reason}"
            )
        draft.delivery = "none"
        if draft.quiet:
            # Its sender reads no reply, and answering an automatic one could start a loop.
            text = None
        elif text and kind == HOLDING_KIND and self._already_in_conversation(message, conversation):
            # The sender is mid-conversation with the team: a fixed "we got
            # your message" would read as a stranger's auto-reply. The note and
            # the notification still go out below.
            text = None
        if text:
            holding = OutboundReply(
                thread_key=message.thread_key,
                in_reply_to=message.provider_message_id,
                to_address=message.sender_address,
                text=text,
                language=language,
                kind=kind,
            )
            try:
                # The client's fixed text: sent even in draft mode (see delivery).
                delivered = self._deliver_once(conversation, row, holding, draft, fixed_text=True)
                draft.delivery = delivered.action
                draft.held_because = delivered.held_because
            except _Unfinished:
                draft.delivery = "none"
            except (_PersonTookOver, _Incomplete):
                raise
            except Exception as exc:
                # A failed holding message must not stop the hand-off itself.
                draft.delivery = "failed"
                logger.warning(
                    "holding message failed for %s: %s",
                    message.provider_message_id,
                    type(exc).__name__,
                )
                report_bug(exc, self._alerts)

        tier: Tier = decision.tier
        self._ensure_bot_owns(conversation.id)
        self._bring_in_a_person("hand_off", message, tier, draft.reason, draft)
        try:
            self._notifier.notify(self._escalation(message, draft, tier))
        except Exception as exc:
            report_bug(exc, self._alerts)
            raise _Incomplete(f"could not notify a person ({type(exc).__name__})") from None
        self._store.pause(conversation.id, f"{tier}: {draft.reason}"[:256])
        self._store.mark_handled(row.id, "handed_off")
        draft.decision = "handed_off"
        self._remember_gap(conversation.id, row.id, draft)
        self._notify("hand_off", message, tier, draft.reason, draft)

    def _remember_gap(self, conversation_id: int, message_id: int, draft: _Draft) -> None:
        """Keep a hand-off's reason code, so a person's reply to it can be told apart later.

        Best effort: a store that cannot keep it costs one future suggestion, never the
        hand-off. Only the id and the code are logged.
        """
        suggestions = self._active.suggestions
        if suggestions is None or not draft.reason_code:
            return
        try:
            record_hand_off_code(
                suggestions,
                message_id=message_id,
                conversation_id=conversation_id,
                code=draft.reason_code,
            )
        except Exception as exc:
            logger.warning(
                "message %s: hand-off code not kept (%s)", message_id, type(exc).__name__
            )
            report_bug(exc, self._alerts)

    def _notify(
        self,
        event: Literal["hand_off", "draft_held"],
        message: IncomingMessage,
        tier: str,
        reason: str,
        draft: _Draft,
    ) -> None:
        """Announce a finished hand-off or held draft. Best effort, after everything else."""
        if self._notifications is None or message.check:
            return
        try:
            outcome = self._notifications.notify(
                event,
                channel=message.channel,
                thread_key=message.thread_key,
                conversation_id=draft.conversation_id,
                category=draft.category or self._config.triage.fallback_category,
                tier=tier or "needs_admin",
                reason=reason,
            )
        except Exception as exc:
            draft.handoff_failures.append("notification")
            draft.notifications.append(f"{event}:failed")
            logger.warning(
                "notification %s failed for %s: %s",
                event,
                message.provider_message_id,
                type(exc).__name__,
            )
            report_bug(exc, self._alerts)
            return
        if outcome != "off":
            draft.notifications.append(f"{event}:{outcome}")

    def _ensure_bot_owns(self, conversation_id: int) -> None:
        """Raise :class:`_PersonTookOver` if a person replied since processing began."""
        current = self._store.get_conversation(conversation_id)
        if current is not None and current.status == "paused_manual":
            raise _PersonTookOver

    def person_replied(
        self,
        channel: str,
        thread_key: str,
        sender_key: str,
        *,
        message_id: str,
        channel_kind: str = "",
        inbox: str = "",
    ) -> AuditRecord:
        """Record that a person replied in this conversation; the bot stays silent there.

        Every later message in the conversation is ``left_for_person`` until
        :meth:`resume`. A message already being processed checks again right
        before it delivers anything, so the bot does not answer over the
        person. ``sender_key`` is the visitor's, used only if the conversation
        is new to the store. ``message_id`` is the person's message, and
        ``channel_kind`` and ``inbox`` where it was written, for the audit
        record. Returns that record, with decision ``person_replied``.
        """
        incoming = IncomingMessage(
            channel=channel,
            thread_key=thread_key,
            provider_message_id=message_id,
            sender_key=sender_key,
            sender_address="",
            text="",
            channel_kind=channel_kind,
            inbox=inbox,
        )
        draft = _Draft(incoming, self.mode_for(channel_kind, inbox))
        try:
            conversation = self._store.conversation_for(channel, thread_key, sender_key)
            draft.conversation_id = conversation.id
            self._count_person_reply(conversation)
            self._store.pause_manual(conversation.id)
            draft.decision = "person_replied"
            draft.reason = PERSON_REPLIED
        except Exception as exc:
            draft.decision = "incomplete"
            draft.reason = f"internal error ({type(exc).__name__})"
            logger.error("person reply %s: internal error %s", message_id, type(exc).__name__)
            report_bug(exc, self._alerts)
        record = draft.freeze(self._clock())
        try:
            self._audit.emit(record)
        except Exception as exc:
            logger.error("audit sink failed for %s: %s", message_id, type(exc).__name__)
            report_bug(exc, self._alerts)
        return record

    def _count_person_reply(self, conversation: Conversation) -> None:
        """Count the reply toward a suggestion when it answers a gap; never fails the reply."""
        suggestions = self._active.suggestions
        if suggestions is None:
            return
        try:
            count_person_reply(suggestions, self._store, conversation, self._clock())
        except Exception as exc:
            logger.warning(
                "conversation %s: reply not counted (%s)", conversation.id, type(exc).__name__
            )
            report_bug(exc, self._alerts)

    def is_paused(self, channel: str, thread_key: str) -> bool:
        """Whether a person owns this conversation, after a hand-off or a reply."""
        found = self._store.find_conversation(channel, thread_key)
        return found is not None and found.status != "bot"

    def a_person_had_it(self, channel: str, thread_key: str) -> bool:
        """Whether a person has ever had this conversation, as the store recorded it.

        True while it is paused (a hand-off or a person's reply), when any
        message in it was handed off or left for a person, and when a person
        sent a held draft there: a reply sent from the draft tab goes out with
        the bot's token, so only the store knows a person chose it. A
        conversation the store has never seen was had by nobody.
        """
        found = self._store.find_conversation(channel, thread_key)
        if found is None:
            return False
        if found.status != "bot":
            return True
        return any(
            (m.direction == "inbound" and m.action in PERSON_HAS_IT)
            or m.review_outcome in SENT_BY_A_PERSON
            for m in self._store.messages_in(found.id)
        )

    def resume(self, channel: str, thread_key: str) -> bool:
        """Give a conversation back to the bot. A person's decision; False if it is unknown.

        The bot reply count restarts, so the per-conversation cap counts
        from the last resume (a resolved conversation resumes) and still stops loops.
        """
        found = self._store.find_conversation(channel, thread_key)
        if found is None:
            return False
        self._store.resume(found.id)
        return True

    def _bring_in_a_person(
        self,
        purpose: HandOffPurpose,
        message: IncomingMessage,
        tier: str,
        reason: str,
        draft: _Draft,
    ) -> None:
        """Run the channel's hand-off steps in order; only failing to open is fatal.

        Note, labels, open, then assign: an assignment made before the
        conversation is open may not be announced (Chatwoot does not notify
        one made while a conversation is pending), so it comes after. A
        check's message (:attr:`IncomingMessage.check`) is assigned to nobody.
        """
        category = draft.category or self._config.triage.fallback_category
        request = HandOffRequest(
            purpose=purpose,
            channel=message.channel,
            thread_key=message.thread_key,
            message_id=message.provider_message_id,
            conversation_id=draft.conversation_id,
            category=category,
            tier=tier or "needs_admin",
            reason=reason,
            labels=handoff_labels(
                purpose,
                category,
                classifier_unavailable=draft.classifier == UNAVAILABLE,
                row=draft.row or f"topic:{category}",
            ),
            note=handoff_note(
                purpose,
                category=category,
                tier=tier or "needs_admin",
                reason=reason,
                sources=draft.sources,
                titles=draft.titles,
                reengaged_after=draft.reengaged_after,
                mode=draft.choice.describe(),
            ),
        )
        actions = self._actions
        for name, step in (
            ("add_internal_note", actions.add_internal_note),
            ("add_labels", actions.add_labels),
        ):
            self._best_effort(name, step, request, message, draft)
        try:
            actions.open_for_person(request)
        except Exception as exc:
            raise _Incomplete(
                f"could not open the conversation for a person ({type(exc).__name__})"
            ) from None
        if not message.check:
            self._best_effort("assign", actions.assign, request, message, draft)

    @staticmethod
    def _best_effort(
        name: str,
        step: Callable[[HandOffRequest], None],
        request: HandOffRequest,
        message: IncomingMessage,
        draft: _Draft,
    ) -> None:
        try:
            step(request)
        except Exception as exc:
            draft.handoff_failures.append(name)
            logger.warning(
                "hand-off step %s failed for %s: %s",
                name,
                message.provider_message_id,
                type(exc).__name__,
            )

    def _escalation(self, message: IncomingMessage, draft: _Draft, tier: str) -> Escalation:
        return Escalation(
            channel=message.channel,
            thread_key=message.thread_key,
            message_id=message.provider_message_id,
            conversation_id=draft.conversation_id,
            category=draft.category or self._config.triage.fallback_category,
            tier=tier or "needs_admin",
            reason=draft.reason,
        )

    def _try_notify(self, message: IncomingMessage, draft: _Draft) -> None:
        try:
            self._notifier.notify(self._escalation(message, draft, draft.tier))
        except Exception as exc:
            logger.error(
                "could not notify a person about %s: %s",
                message.provider_message_id,
                type(exc).__name__,
            )
            report_bug(exc, self._alerts)
