"""The steps a settings change takes outside the service: Chatwoot and the secret store.

Some settings do not live in a settings version. The assistant's name and icon
are Chatwoot's agent bot, whether the assistant answers an inbox is whether the
bot is attached to it, and a notification's webhook address or a history token
is a secret. The service holds no credential for any of them, so it asks the
host's step broker, over a Unix socket, one JSON line each way
(``deploy/chatwoot/step_broker.py``).

A publish plans its steps from what changed (:func:`plan_steps`) and runs them
before the version is saved (:meth:`inbox_core.chatwoot.live.LiveSettings.save`):
a step that fails refuses the publish with the host's own sentence, and nothing
is saved. Every step is idempotent, so a publish tried again after a failure or
a stale base is safe.

**Secrets.** A secret is typed once, goes to the broker and no further, and is
never read back by the console: the broker answers only whether it is set and
its last four characters. The service reads the values itself, when it builds a
version (:class:`SecretLayer`), because a notification's address is needed to
send. A version holds the ``${VARIABLE}`` placeholder, never the secret.
"""

from __future__ import annotations

import json
import re
import socket
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal, Protocol

from inbox_core.config import ClientConfig

__all__ = [
    "HISTORY_TOKEN",
    "BrokerHostSteps",
    "BrokerUnreachableError",
    "HostSteps",
    "RouteLabels",
    "SecretLayer",
    "Step",
    "StepFailed",
    "plan_steps",
    "secret_problems_for",
]

HISTORY_TOKEN = "CHATWOOT_HISTORY_TOKEN"  # noqa: S105 - the name it is kept under, not a value
"""The name the history reader's token is kept under: an agent's, since a bot's may not list."""

MAX_SECRET = 2048
_VALUE = re.compile(rf"[\x21-\x7e]{{1,{MAX_SECRET}}}")
_NAME = re.compile(r"[A-Z][A-Z0-9_]{1,63}")
_REASON = 300


class StepFailed(Exception):  # noqa: N818 - a refusal the console explains, not an error
    """A step could not be done. ``reason`` is a plain sentence that never holds a secret."""

    def __init__(self, reason: str, step: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.step = step


class BrokerUnreachableError(Exception):
    """A version needs a stored secret and the host's step broker could not be reached."""


@dataclass(frozen=True)
class Step:
    """One thing to do in Chatwoot or the secret store.

    ``bot_profile`` changes the one agent bot's name and/or icon in place
    (``name``, ``icon``; an empty icon removes it); ``bot_inbox`` attaches
    (``on``) or detaches the bot for ``inbox``; ``secret`` stores ``value``
    under ``name``; ``route_rule`` makes the one Chatwoot automation rule that
    assigns a conversation opened with ``label`` to the team or agent called
    ``name`` (``assignee_kind`` says which when a team and an agent share it).
    """

    kind: Literal["bot_profile", "bot_inbox", "secret", "route_rule"]
    name: str | None = None
    icon: str | None = None
    inbox: int | None = None
    on: bool | None = None
    value: str = field(default="", repr=False)
    label: str | None = None
    assignee_kind: Literal["team", "agent"] | None = None

    def as_request(self) -> dict[str, Any]:
        """The broker's form of the step."""
        body: dict[str, Any] = {"kind": self.kind}
        if self.kind == "secret":
            body.update(name=self.name, value=self.value)
        elif self.kind == "bot_inbox":
            body.update(inbox=self.inbox, on=self.on)
        elif self.kind == "route_rule":
            body.update(label=self.label, name=self.name, assignee_kind=self.assignee_kind)
        else:
            if self.name is not None:
                body["name"] = self.name
            if self.icon is not None:
                body["icon"] = self.icon
        return body


class HostSteps(Protocol):
    """What the service asks of the host."""

    def run(self, steps: Sequence[Step]) -> None:
        """Do each step in order; raise :class:`StepFailed` at the first that cannot be done."""

    def view(self) -> dict[str, Any]:
        """The Chatwoot side as it is: ``bot``, ``inboxes`` and ``secrets`` (set and last four)."""

    def secrets(self) -> dict[str, str]:
        """Every stored secret's value, for the service to build a version with."""

    def routes(self) -> dict[str, Any]:
        """The automation rules that route a hand-off, and who one can be given to.

        ``routes`` maps a route label to ``{"kind", "id", "name"}`` (a team or an agent),
        ``teams`` and ``agents`` list ``{"id", "name"}``, and ``automation_path`` is
        Chatwoot's Automation page.
        """


class BrokerHostSteps:
    """The host's step broker, on a Unix socket."""

    def __init__(self, path: str, *, timeout: float = 60.0) -> None:
        self._path = path
        self._timeout = timeout

    def _call(self, request: Mapping[str, Any]) -> Any:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(self._timeout)
                connection.connect(self._path)
                connection.sendall(json.dumps(request).encode() + b"\n")
                connection.shutdown(socket.SHUT_WR)
                raw = b""
                while chunk := connection.recv(65536):
                    raw += chunk
        except OSError as exc:
            raise StepFailed(
                f"the host's step broker is not reachable ({type(exc).__name__})"
            ) from None
        try:
            answer = json.loads(raw)
        except ValueError:
            raise StepFailed("the host's step broker answered with something else") from None
        if not isinstance(answer, dict):
            raise StepFailed("the host's step broker answered with something else")
        if answer.get("ok") is not True:
            why = answer.get("error")
            step = answer.get("step")
            raise StepFailed(
                why[:_REASON] if isinstance(why, str) and why else "the host refused the step",
                step[:_REASON] if isinstance(step, str) else "",
            )
        return answer.get("value")

    def run(self, steps: Sequence[Step]) -> None:
        """Send the steps in one call; the broker does them in order and stops at a failure."""
        self._call({"op": "steps", "steps": [step.as_request() for step in steps]})

    def view(self) -> dict[str, Any]:
        """The bot, the account's inboxes and each secret's state, with no value in it."""
        value = self._call({"op": "view"})
        if not isinstance(value, dict):
            raise StepFailed("the host's step broker answered with something else")
        return value

    def secrets(self) -> dict[str, str]:
        """The stored secrets' values."""
        value = self._call({"op": "secrets"})
        if not isinstance(value, dict):
            raise StepFailed("the host's step broker answered with something else")
        return {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, str)}

    def routes(self) -> dict[str, Any]:
        """The route rules, and the teams and agents a new one may name."""
        value = self._call({"op": "routes"})
        if not isinstance(value, dict):
            raise StepFailed("the host's step broker answered with something else")
        return value


class RouteLabels:
    """The route labels some Chatwoot rule assigns, read from the broker and kept briefly.

    A hand-off asks this once for its labels, so the broker is read at most once
    in ``ttl`` seconds however many hand-offs there are. A broker that cannot be
    reached answers the last labels it gave, or none before any read: the hand-off
    then goes where it went before routes existed. The failure is kept for ``ttl``
    too, so a slow broker holds up one hand-off, not every one.
    """

    def __init__(
        self,
        steps: HostSteps,
        *,
        ttl: float = 15.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._steps = steps
        self._ttl = ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._read_at: float | None = None
        self._labels: frozenset[str] = frozenset()

    def __call__(self) -> frozenset[str]:
        """The labels, from the last read when it is recent enough."""
        with self._lock:
            if self._read_at is not None and self._clock() - self._read_at < self._ttl:
                return self._labels
            # Stamped when the read ends, not when it starts: a read that takes longer than
            # the ttl would otherwise be stale as the lock is released and the next hand-off
            # would read again, one after another.
            try:
                seen = self._steps.routes().get("routes", {})
            except (StepFailed, AttributeError):
                # A failed read is kept for the ttl too: with the broker slow, one hand-off
                # waits for it and the rest answer from the last labels read, or none.
                self._read_at = self._clock()
                return self._labels
            self._labels = frozenset(label for label in seen if isinstance(label, str))
            self._read_at = self._clock()
            return self._labels


class SecretLayer:
    """The environment a version is built with: the process's, the stored secrets, then typed ones.

    ``typing`` makes secrets typed in a draft that is being checked visible to
    the build in that thread alone, so a draft is checked with the address it
    is about to save, and a stored one is used by every other build.
    """

    def __init__(self, base: Mapping[str, str], steps: HostSteps | None) -> None:
        self._base = base
        self._steps = steps
        self.unreachable = False
        self._typed: ContextVar[Mapping[str, str]] = ContextVar(
            "typed_secrets", default=MappingProxyType({})
        )

    def env(self) -> Mapping[str, str]:
        """The process's environment with the stored secrets over it and typed ones over those."""
        merged = dict(self._base)
        if self._steps is not None:
            # A broker that cannot be reached leaves the process's own values and sets
            # ``unreachable``, so a build that then lacks a secret says the broker is why
            # (:class:`BrokerUnreachableError`) and is tried again, not recorded as failed.
            self.unreachable = False
            try:
                merged.update(self._steps.secrets())
            except StepFailed:
                self.unreachable = True
        merged.update(self._typed.get())
        return merged

    @contextmanager
    def typing(self, values: Mapping[str, str]) -> Iterator[None]:
        """Show ``values`` to every build made inside the block, in this thread."""
        token = self._typed.set(dict(values))
        try:
            yield
        finally:
            self._typed.reset(token)


def secret_problems_for(config: ClientConfig, typed: Mapping[str, str]) -> list[str]:
    """What is wrong with the secrets typed with a draft; names a field, never a value."""
    allowed = {HISTORY_TOKEN, *config.notifications.variables}
    problems = []
    for name, value in typed.items():
        if not _NAME.fullmatch(name) or name not in allowed:
            problems.append(
                f"{name} is not a secret this draft reads: a notification address's "
                f"${{VARIABLE}} or {HISTORY_TOKEN}"
            )
        elif not _VALUE.fullmatch(value):
            problems.append(f"{name} must be one line of visible characters, at most {MAX_SECRET}")
    return problems


def plan_steps(
    *,
    live: ClientConfig,
    draft: ClientConfig,
    inboxes: Mapping[int, bool],
    attached: Mapping[int, bool],
    typed: Mapping[str, str],
) -> list[Step]:
    """The steps that take Chatwoot from the running version to the draft.

    ``inboxes`` is what the author wants for each inbox they touched and
    ``attached`` where the bot is now; an inbox already as wanted needs no step.
    The bot's name and icon are compared with the running version, not read
    from Chatwoot, so a rename is one step however often it is published.
    """
    steps: list[Step] = []
    for name, value in typed.items():
        steps.append(Step("secret", name=name, value=value))
    for inbox, on in sorted(inboxes.items()):
        if attached.get(inbox) != on:
            steps.append(Step("bot_inbox", inbox=inbox, on=on))
    named = draft.agent.name if draft.agent.name != live.agent.name else None
    icon = (draft.agent.icon or "") if draft.agent.icon != live.agent.icon else None
    # Clearing the name leaves the bot's name as it is: Chatwoot's bot always has one.
    if named is not None or icon is not None:
        steps.append(Step("bot_profile", name=named, icon=icon))
    return steps
