"""Delivery: the mode gate, the language gate, send caps, and the one path to the public.

Three modes and one question: given the mode, the reply's language and the
caps, where may this reply go?

- ``off``: nowhere. Nothing is sent and nothing is drafted. The pipeline still
  records and still escalates, because knowing about a sensitive message is not
  something a delivery switch should be able to turn off.
- ``draft``: held for a person to review. Never sent.
- ``auto``: sent, but only in a language the client has signed off for
  automatic sending, only within the caps, and only if the handler did not ask
  for approval. Every reason not to send holds the reply for review rather than
  dropping it.

The client's own fixed text (``fixed_text``: the holding message of a
hand-off, written in the client's configuration, never by a model) is sent in
``draft`` and ``auto`` alike, in any language it is written in, within the
caps: draft mode and the language sign-off exist to stop the model's words,
and a visitor handed to a person must be told so. ``off`` still sends nothing.

A ``preface`` given to :meth:`Delivery.deliver` (the client's line saying the
replies are automated; see :mod:`inbox_core.pipeline`) goes before the reply's
text, after a blank line, only when the reply is sent: a held reply is a draft
a person sends as their own, so it is held, and later released, without it.
It is part of the text the sink sends, so a channel's length limit counts it.

:class:`ReplySink` is what a channel implements. Its ``send_to_public`` is
called from exactly one place in this package, ``Delivery._send``, which is
reached from two methods only: :meth:`Delivery.deliver`, after the route has
been decided as ``send``, and :meth:`Delivery.release_approved`, when a person
approved a held draft and delivery is not ``off``. A test walks the package
source to keep it that way.

**A mode per channel and per inbox.** The mode need not be one for every
channel. :class:`DeliveryModes` decides it per message, from where the message
came in: its channel kind (one of :data:`CHANNEL_KINDS`: the website chat,
Messenger, Instagram, WhatsApp, email) and its inbox (a Chatwoot inbox id). It has two
layers, each a :class:`ModeSettings` with an optional mode for every channel,
modes by channel kind and modes by inbox:

1. ``override``, the runtime settings (``INBOX_CORE_MODE``,
   ``INBOX_CORE_MODE_CHANNELS`` and ``INBOX_CORE_MODE_INBOXES`` for the
   Chatwoot service, which the demo host's ``inbox-core-deploy set-mode``
   writes), and
2. ``client``, the client's ``[delivery]`` table: ``mode``, then
   ``[delivery.channels]`` and ``[delivery.inboxes]``.

A runtime ``off`` for every channel is the kill switch: it stops every
message, whatever either layer sets for its channel or inbox (those settings
are kept, and apply again once the runtime mode is changed). Otherwise, within
a layer the most specific setting wins: the inbox's, then the channel kind's,
then the layer's mode for every channel; and the first layer that has a
setting for the message decides, so any other runtime mode for every channel
replaces everything the client's file says, as a single runtime mode always
did. The client's own ``off`` for every channel is not a kill switch: its
channel and inbox settings still win over it. The result, a
:class:`ModeChoice`, names the mode, the layer and the level it came from,
for the audit record and staff's notes.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, tzinfo
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, Protocol, runtime_checkable

from inbox_core.messages import CHANNEL_KINDS, OutboundReply

if TYPE_CHECKING:
    from inbox_core.config import DeliveryPolicy

__all__ = [
    "CHANNEL_KINDS",
    "HANDLER_APPROVAL",
    "CapDecision",
    "Delivery",
    "DeliveryAction",
    "DeliveryMode",
    "DeliveryModes",
    "DeliveryResult",
    "InMemorySendCaps",
    "ModeChoice",
    "ModeLayer",
    "ModeSettings",
    "ReleaseRefusedError",
    "ReplySink",
    "Route",
    "SendCaps",
    "choose_route",
    "parse_mode",
    "parse_mode_list",
]

logger = logging.getLogger("inbox_core.delivery")


class DeliveryMode(StrEnum):
    """How replies are delivered: not at all, as drafts, or automatically."""

    OFF = "off"
    DRAFT = "draft"
    AUTO = "auto"


def parse_mode(value: str | None) -> DeliveryMode:
    """Read a mode from a setting. Anything unrecognised reads as ``off``.

    Fail-closed parsing rather than a raise: a typo in a runtime setting must
    stop the assistant, not crash it, and certainly not fall through to a mode
    that sends. (A configuration file is stricter: an unknown mode there is a
    :class:`inbox_core.config.ConfigError`.)
    """
    candidate = (value or "").strip().lower()
    try:
        return DeliveryMode(candidate)
    except ValueError:
        if candidate:
            logger.warning("unknown delivery mode; treating it as off")
        return DeliveryMode.OFF


ModeLayer = Literal["override", "client"]
"""Where a mode was set: the runtime settings, or the client's configuration."""

INBOX_ID = re.compile(r"^[1-9][0-9]{0,17}$")
"""An inbox as the configuration names it: Chatwoot's inbox id, a positive whole number."""

CHANNEL_NAMES: Mapping[str, str] = MappingProxyType(
    {
        "web_widget": "the website chat",
        "messenger": "Messenger",
        "instagram": "Instagram",
        "whatsapp": "WhatsApp",
        "email": "email",
        "zalo": "Zalo",
    }
)
"""How staff know each channel kind, for notes."""

_STRICTNESS = (DeliveryMode.OFF, DeliveryMode.DRAFT, DeliveryMode.AUTO)


def _kinds_text() -> str:
    return ", ".join(CHANNEL_KINDS[:-1]) + f" or {CHANNEL_KINDS[-1]}"


@dataclass(frozen=True)
class ModeSettings:
    """One layer of delivery modes: for every channel, by channel kind and by inbox.

    ``mode`` is the layer's mode for every channel, or None when the layer
    leaves it to the next one. ``channels`` maps a channel kind (one of
    :data:`CHANNEL_KINDS`) to its mode, and ``inboxes`` an inbox id (Chatwoot's,
    a positive whole number, as text) to its mode. A key outside those is an
    error, never ignored: a setting that names a channel no message has would
    otherwise silently change nothing. Raises ``ValueError`` listing every
    problem; ``where`` prefixes each (``delivery`` for the client's file).
    """

    mode: DeliveryMode | None = None
    channels: Mapping[str, DeliveryMode] = field(default_factory=dict)
    inboxes: Mapping[str, DeliveryMode] = field(default_factory=dict)
    where: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "channels", MappingProxyType(dict(self.channels)))
        object.__setattr__(self, "inboxes", MappingProxyType(dict(self.inboxes)))
        prefix = f"{self.where}." if self.where else ""
        problems: list[str] = []
        # Read as plain objects: a caller may pass anything, and each is checked.
        given: object = self.mode
        if given is not None and not isinstance(given, DeliveryMode):
            problems.append(f"{prefix}mode must be one of off, draft, auto")
        channels: Iterable[tuple[object, object]] = self.channels.items()
        inboxes: Iterable[tuple[object, object]] = self.inboxes.items()
        for kind, mode in channels:
            if kind not in CHANNEL_KINDS:
                problems.append(
                    f"{prefix}channels names {kind!r}, which is not a channel: use {_kinds_text()}"
                )
            elif not isinstance(mode, DeliveryMode):
                problems.append(f"{prefix}channels.{kind} must be one of off, draft, auto")
        for inbox, mode in inboxes:
            if not isinstance(inbox, str) or not INBOX_ID.match(inbox):
                problems.append(
                    f"{prefix}inboxes names {inbox!r}, which is not an inbox id: "
                    "name a Chatwoot inbox by its number (the one in its settings page's address)"
                )
            elif not isinstance(mode, DeliveryMode):
                problems.append(f"{prefix}inboxes.{inbox} must be one of off, draft, auto")
        if problems:
            raise ValueError("; ".join(problems))

    @property
    def empty(self) -> bool:
        """True when the layer sets nothing, leaving every message to the next."""
        return self.mode is None and not self.channels and not self.inboxes

    def pick(self, channel_kind: str, inbox: str) -> tuple[DeliveryMode, str] | None:
        """The most specific mode this layer has for a message, and its level; None if none."""
        if inbox and inbox in self.inboxes:
            return self.inboxes[inbox], f"inbox {inbox}"
        if channel_kind and channel_kind in self.channels:
            return self.channels[channel_kind], f"channel {channel_kind}"
        if self.mode is not None:
            return self.mode, "global"
        return None

    def every_mode(self) -> tuple[DeliveryMode, ...]:
        """Every mode the layer sets, at any level."""
        found = () if self.mode is None else (self.mode,)
        return (*found, *self.channels.values(), *self.inboxes.values())


def mode_origin(layer: str, level: str) -> str:
    """Where a mode was set, in words, from a :class:`ModeChoice`'s layer and level."""
    whose = "the runtime setting" if layer == "override" else "the client's setting"
    if level.startswith("channel "):
        kind = level.removeprefix("channel ")
        return f"{whose} for {CHANNEL_NAMES.get(kind, kind)}"
    if level.startswith("inbox "):
        return f"{whose} for inbox {level.removeprefix('inbox ')}"
    return f"{whose} for every channel"


@dataclass(frozen=True)
class ModeChoice:
    """The mode a message is delivered under, and where it was set.

    ``layer`` is ``override`` (the runtime settings) or ``client`` (the
    client's configuration); ``level`` is ``global``, ``channel <kind>`` or
    ``inbox <id>``. :attr:`source` joins them for the audit record
    (``client channel email``); :meth:`origin` and :meth:`describe` say it
    for staff.
    """

    mode: DeliveryMode
    layer: ModeLayer
    level: str

    @property
    def source(self) -> str:
        """``<layer> <level>``, such as ``override global`` or ``client inbox 12``."""
        return f"{self.layer} {self.level}"

    def origin(self) -> str:
        """Where the mode was set, for staff: ``the client's setting for email``."""
        return mode_origin(self.layer, self.level)

    def describe(self) -> str:
        """The mode and where it was set, for a note: ``draft, the client's setting for email``."""
        return f"{self.mode.value}, {self.origin()}"


@dataclass(frozen=True)
class DeliveryModes:
    """The delivery mode of each message: the runtime layer, then the client's.

    See the module docstring, "A mode per channel and per inbox". ``client``
    must set a mode for every channel, so every message has one.
    """

    client: ModeSettings
    override: ModeSettings = field(default_factory=ModeSettings)

    def __post_init__(self) -> None:
        if self.client.mode is None:
            raise ValueError("the client's modes need a mode for every channel")

    @classmethod
    def single(cls, mode: DeliveryMode) -> DeliveryModes:
        """One mode for every message, as before modes per channel."""
        return cls(ModeSettings(mode=mode))

    def resolve(self, channel_kind: str = "", inbox: str = "") -> ModeChoice:
        """The mode for a message from ``inbox`` of ``channel_kind``; either may be unknown."""
        if self.override.mode is DeliveryMode.OFF:
            return ModeChoice(DeliveryMode.OFF, "override", "global")
        layers: tuple[tuple[ModeLayer, ModeSettings], ...] = (
            ("override", self.override),
            ("client", self.client),
        )
        for layer, settings in layers:
            picked = settings.pick(channel_kind, inbox)
            if picked is not None:
                return ModeChoice(picked[0], layer, picked[1])
        raise AssertionError("the client layer always has a mode")  # pragma: no cover

    def strictest(self) -> DeliveryMode:
        """The strictest mode any setting gives, for a message whose origin is unknown.

        Every setting is counted, even one the runtime layer hides, so it may
        be stricter than any message's mode: it is for failing closed.
        """
        found = (*self.override.every_mode(), *self.client.every_mode())
        return min(found, key=_STRICTNESS.index)


def parse_mode_list(value: str | None, *, setting: str) -> dict[str, DeliveryMode]:
    """``key=mode,key=mode`` from a runtime setting, such as ``web_widget=auto,email=draft``.

    Unlike :func:`parse_mode`, anything it cannot read raises ``ValueError``
    naming ``setting``: an entry that cannot be read names no channel to fail
    closed for, and ignoring it would leave a channel in a mode nobody chose.
    Whether each key is a known channel kind or inbox id is checked by
    :class:`ModeSettings`.
    """
    found: dict[str, DeliveryMode] = {}
    for entry in (value or "").split(","):
        text = entry.strip()
        if not text:
            continue
        key, equals, mode = (part.strip() for part in text.partition("="))
        if not equals or not key:
            raise ValueError(f"{setting}: {text!r} is not key=mode")
        if mode not in {m.value for m in DeliveryMode}:
            raise ValueError(f"{setting}: the mode for {key!r} must be one of off, draft, auto")
        if key in found:
            raise ValueError(f"{setting}: {key!r} is named twice")
        found[key] = DeliveryMode(mode)
    return found


class Route(StrEnum):
    """Where a reply goes: nowhere, to a person for review, or to the public."""

    NONE = "none"
    HOLD = "hold"
    SEND = "send"


DeliveryAction = Literal["none", "held", "sent"]
"""What delivery did, for the audit record."""


@dataclass(frozen=True)
class DeliveryResult:
    """What delivery did with one reply.

    ``provider_ref`` is whatever id the channel returned (a draft id, a
    message id). ``held_because`` says why a reply was not sent, as a short
    fixed phrase. ``prefaced`` says the reply was sent with a ``preface``
    before it (see :meth:`Delivery.deliver`).
    """

    route: Route
    action: DeliveryAction
    provider_ref: str | None = None
    held_because: str = ""
    prefaced: bool = False


@dataclass(frozen=True)
class CapDecision:
    """Whether a send is within the caps, and if not, which cap stopped it."""

    allowed: bool
    cap: str = ""
    reason: str = ""

    @classmethod
    def allow(cls) -> CapDecision:
        """Within every cap."""
        return cls(allowed=True)

    @classmethod
    def refuse(cls, cap: str, reason: str) -> CapDecision:
        """Stopped by ``cap``, with a reason made of numbers only."""
        return cls(allowed=False, cap=cap, reason=reason)


@runtime_checkable
class SendCaps(Protocol):
    """The bounds on how much one day and one sender can receive."""

    def allows(self, sender_key: str, thread_key: str) -> CapDecision:
        """Whether one more send to this sender, in this conversation, is allowed."""
        ...

    def record_send(self, sender_key: str, thread_key: str) -> None:
        """Count a send that just happened."""
        ...


class InMemorySendCaps:
    """Daily and per-sender caps counted in memory, per process.

    The per-sender cap counts conversations, not messages, so two replies in
    one conversation count once. "Today" is the organisation's local day, in
    ``timezone``: a server clock in UTC would otherwise roll the cap over in
    the middle of the organisation's morning. A deployment with more than one
    process, or that restarts, should count from its store instead (see
    :class:`inbox_core.store.StoreSendCaps`).
    """

    def __init__(
        self,
        *,
        daily_cap: int = 30,
        per_sender_cap: int = 2,
        timezone: tzinfo = UTC,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if daily_cap < 1 or per_sender_cap < 1:
            raise ValueError("caps must be positive")
        self.daily_cap = daily_cap
        self.per_sender_cap = per_sender_cap
        self._zone = timezone
        self._clock = clock
        self._day: date | None = None
        self._sent = 0
        self._threads: dict[str, set[str]] = {}

    def retune(self, policy: DeliveryPolicy) -> None:
        """Take new limits and timezone from ``policy``, keeping today's counts."""
        self.daily_cap = policy.daily_send_cap
        self.per_sender_cap = policy.per_sender_daily_cap
        self._zone = policy.zone

    @classmethod
    def from_policy(cls, policy: DeliveryPolicy) -> InMemorySendCaps:
        """Caps with the limits and timezone from a client's delivery policy."""
        return cls(
            daily_cap=policy.daily_send_cap,
            per_sender_cap=policy.per_sender_daily_cap,
            timezone=policy.zone,
        )

    @property
    def sent_today(self) -> int:
        """Sends counted on the current local day."""
        self._roll()
        return self._sent

    def _roll(self) -> None:
        today = self._clock().astimezone(self._zone).date()
        if today != self._day:
            self._day = today
            self._sent = 0
            self._threads = {}

    def allows(self, sender_key: str, thread_key: str) -> CapDecision:
        """Within the daily cap, and within the per-sender conversation cap."""
        self._roll()
        if self._sent >= self.daily_cap:
            return CapDecision.refuse("daily", f"{self._sent} of {self.daily_cap} sent today")
        threads = self._threads.get(sender_key, set())
        if thread_key not in threads and len(threads) >= self.per_sender_cap:
            return CapDecision.refuse(
                "per_sender",
                f"{len(threads)} of {self.per_sender_cap} conversations for this sender today",
            )
        return CapDecision.allow()

    def record_send(self, sender_key: str, thread_key: str) -> None:
        """Count one send."""
        self._roll()
        self._sent += 1
        self._threads.setdefault(sender_key, set()).add(thread_key)


@runtime_checkable
class ReplySink(Protocol):
    """A channel's outbound side: one way to the public, one way to a person.

    ``send_to_public`` delivers to the person who wrote in. ``hold_for_review``
    leaves the reply where a person can approve it (a Gmail draft, a private
    note, a review queue) and must never reach the public. Both return the
    channel's id for what they created, or None.
    """

    def send_to_public(self, reply: OutboundReply) -> str | None:
        """Send ``reply`` to the public. Called only by :class:`Delivery`."""
        ...

    def hold_for_review(self, reply: OutboundReply) -> str | None:
        """Hold ``reply`` for a person to review. Never reaches the public."""
        ...


HANDLER_APPROVAL = "the handler asked for approval"
"""Why a reply was held when its handler set ``requires_approval``."""


def choose_route(
    mode: DeliveryMode,
    language: str,
    auto_languages: frozenset[str],
    *,
    requires_approval: bool = False,
    approval_reason: str = HANDLER_APPROVAL,
    fixed_text: bool = False,
) -> tuple[Route, str]:
    """Where a reply may go before caps are considered, and why not further.

    A pure table: ``off`` is nowhere, ``draft`` is held, and ``auto`` sends
    only a reply in a signed-off language that did not ask for approval.
    ``approval_reason`` is the fixed phrase recorded when approval holds it.
    ``fixed_text`` (the client's own words, such as the holding message) is
    sent in any mode but ``off``.
    """
    if mode is DeliveryMode.OFF:
        return Route.NONE, "delivery is off"
    if fixed_text:
        return Route.SEND, ""
    if mode is DeliveryMode.DRAFT:
        return Route.HOLD, "draft mode"
    if requires_approval:
        return Route.HOLD, approval_reason
    if language not in auto_languages:
        return Route.HOLD, f"language {language} is not signed off for automatic sending"
    return Route.SEND, ""


class ReleaseRefusedError(RuntimeError):
    """A person's approval cannot be delivered, because delivery is ``off``."""


@dataclass
class Delivery:
    """Delivers replies through a sink under a mode, language gates and caps.

    This is the only object in the package that may call
    :meth:`ReplySink.send_to_public`.
    """

    sink: ReplySink
    mode: DeliveryMode
    auto_languages: frozenset[str]
    caps: SendCaps

    def __post_init__(self) -> None:
        if not isinstance(self.auto_languages, frozenset):
            raise ValueError("auto_languages must be a frozenset of language codes")

    def deliver(
        self,
        reply: OutboundReply,
        *,
        sender_key: str,
        requires_approval: bool = False,
        approval_reason: str = HANDLER_APPROVAL,
        fixed_text: bool = False,
        preface: str = "",
        mode: DeliveryMode | None = None,
        check: bool = False,
    ) -> DeliveryResult:
        """Route ``reply`` and deliver it. A failed send propagates and is not counted.

        ``fixed_text`` says the reply is the client's own fixed text, not a
        model's (see :func:`choose_route`); the caps still apply to it.
        ``preface`` is put before the text, after a blank line, only if the
        reply is sent; a held reply never has it. ``mode`` is this reply's
        mode when it is not :attr:`mode` (see :class:`DeliveryModes`).
        ``check`` says the reply answers a check's own message: it is neither
        counted against the caps nor held by them, so a check cannot use up the
        day's sends that people's messages need. The mode and language gates
        still apply.
        """
        route, why = choose_route(
            self.mode if mode is None else mode,
            reply.language,
            self.auto_languages,
            requires_approval=requires_approval,
            approval_reason=approval_reason,
            fixed_text=fixed_text,
        )
        if route is Route.NONE:
            return DeliveryResult(Route.NONE, "none", None, why)
        if route is Route.SEND and not check:
            decision = self.caps.allows(sender_key, reply.thread_key)
            if not decision.allowed:
                route, why = Route.HOLD, f"{decision.cap} cap reached"
        if route is Route.HOLD:
            return DeliveryResult(Route.HOLD, "held", self.sink.hold_for_review(reply), why)
        if preface:
            reply = replace(reply, text=f"{preface}\n\n{reply.text}")
        ref = self._send(reply)
        if not check:
            self.caps.record_send(sender_key, reply.thread_key)
        return DeliveryResult(Route.SEND, "sent", ref, "", prefaced=bool(preface))

    def release_approved(
        self, reply: OutboundReply, *, sender_key: str, mode: DeliveryMode | None = None
    ) -> DeliveryResult:
        """Send a held draft a person approved. Refused only when delivery is ``off``.

        The mode, language and handler gates exist to stop the assistant
        sending on its own; a person approving a specific text is the decision
        those gates defer to, so they do not apply. The caps do not apply
        either (they bound the assistant, not staff), but the send is counted.
        ``off`` is the switch that stops all delivery, so it refuses.
        ``mode`` is the draft's conversation's mode when it is not :attr:`mode`.
        """
        if (self.mode if mode is None else mode) is DeliveryMode.OFF:
            raise ReleaseRefusedError("delivery is off")
        ref = self._send(reply)
        self.caps.record_send(sender_key, reply.thread_key)
        return DeliveryResult(Route.SEND, "sent", ref, "")

    def _send(self, reply: OutboundReply) -> str | None:
        return self.sink.send_to_public(reply)
