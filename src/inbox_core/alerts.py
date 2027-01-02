"""Operator alerts: telling whoever runs the service that it cannot do its job.

A client's ``[notifications]`` (:mod:`inbox_core.notify`) tell its staff about
conversations. An operator, the person who deploys the service, needs to hear
about the service itself, from one place for every client it runs:
``INBOX_CORE_ALERT_URL``, an Apprise URL such as a Discord webhook, read from
the environment and never written in a client's configuration.

With it set:

- Hand-offs and held drafts are notified there too
  (:func:`with_operator_alerts` adds it to the client's notification URLs,
  keeping the client's own events, quiet hours and link; a client without
  ``[notifications]`` gets ``hand_off`` and ``draft_held``).
- The pipeline calls :meth:`OperatorAlerts.model_unavailable` when the
  classifier cannot be reached. The model gateway's refusal once the daily
  budget is spent (any error that names the budget, such as the demo's "the
  daily model budget is spent", or LiteLLM's own "crossed budget") is
  ``model_budget``; any other failure is ``model_unavailable``, which behind a
  gateway with fallback means every route failed. Either way
  every message then goes to a person with the holding message, which is what
  the alert says.

- The pipeline, the Chatwoot service and the reminders call
  :meth:`OperatorAlerts.internal_error` (through
  :func:`inbox_core.observability.report_bug`) when they catch an unexpected
  exception, a bug: a message that cannot be handled, or a delivery, a store
  write or a notification that fails; once a day for each exception type.

An alert is sent at most once a UTC day for each kind: the day's key is
claimed in the store (:meth:`inbox_core.store.ConversationStore.claim_reminder`)
before sending, so a restart or a second worker does not repeat it, and a
failed send gives the claim back for the next message to try. It is built from
fixed phrases and the organisation's name only: no text from the provider's
error, which can echo the prompt or a key, and nothing about any message.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Literal

from inbox_core.config import ClientConfig, NotificationPolicy
from inbox_core.notify import NotificationTransport

__all__ = [
    "ALERT_URL_SETTING",
    "AlertKind",
    "AlertOutcome",
    "OperatorAlerts",
    "model_failure_kind",
    "with_operator_alerts",
]

ALERT_URL_SETTING = "INBOX_CORE_ALERT_URL"
"""The environment variable holding the operator's Apprise URL."""

AlertKind = Literal["model_budget", "model_unavailable", "internal_error"]
"""What an operator alert is about."""

AlertOutcome = Literal["sent", "already"]
"""What :meth:`OperatorAlerts.model_unavailable` did: sent it, or it was sent today."""

_HEADLINES: dict[AlertKind, str] = {
    "model_budget": "the daily model budget is used up",
    "model_unavailable": "the model cannot be reached",
    "internal_error": "the service hit a bug",
}

_EFFECTS: dict[AlertKind, str] = {
    "model_budget": (
        "Every message gets the holding message and goes to a person "
        "until the budget's 24-hour window renews."
    ),
    "model_unavailable": (
        "Every message gets the holding message and goes to a person until the model answers again."
    ),
    "internal_error": (
        "The service caught an unexpected error. Where it stopped a reply, the message "
        "went to a person with the holding message. "
        "The stack trace is in error tracking, with no message text."
    ),
}


def model_failure_kind(error: BaseException) -> AlertKind:
    """``model_budget`` for the gateway's spent-budget refusal, else ``model_unavailable``."""
    return "model_budget" if "budget" in str(error).lower() else "model_unavailable"


def with_operator_alerts(config: ClientConfig, env: Mapping[str, str]) -> ClientConfig:
    """``config`` with the operator's alert URL among its notification URLs, if one is set.

    The URL itself stays in the environment: the policy holds the
    ``${INBOX_CORE_ALERT_URL}`` placeholder, which the notifier fills in.
    """
    if not env.get(ALERT_URL_SETTING, "").strip():
        return config
    placeholder = f"${{{ALERT_URL_SETTING}}}"
    policy = config.notifications
    if placeholder in policy.urls:
        return config
    if policy.enabled:
        policy = dataclasses.replace(policy, urls=(*policy.urls, placeholder))
    else:
        policy = NotificationPolicy(urls=(placeholder,))
    return dataclasses.replace(config, notifications=policy)


class OperatorAlerts:
    """Sends operator alerts, each kind at most once a UTC day.

    ``claim`` takes a key and returns False if it was already taken;
    ``release`` gives it back. A store's ``claim_reminder`` and
    ``release_reminder`` make the once-a-day hold across restarts.
    """

    def __init__(
        self,
        transport: NotificationTransport,
        *,
        organisation: str,
        claim: Callable[[str], bool],
        release: Callable[[str], None],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._transport = transport
        self._organisation = organisation
        self._claim = claim
        self._release = release
        self._clock = clock

    def model_unavailable(self, error: BaseException) -> AlertOutcome:
        """Alert that the model failed, unless this kind was alerted today. Raises on failure."""
        kind = model_failure_kind(error)
        day = self._clock().astimezone(UTC).date().isoformat()
        key = f"alert:{kind}:{day}"
        if not self._claim(key):
            return "already"
        title = f"{self._organisation}: {_HEADLINES[kind]}"
        body = f"Alert: {kind}\n{_EFFECTS[kind]}"
        try:
            self._transport.notify_staff(title, body)
        except BaseException:
            self._release(key)
            raise
        return "sent"

    def internal_error(self, exception_type: str) -> AlertOutcome:
        """Alert that the service hit a bug, once a UTC day for each exception type.

        It names the exception's type only, never its text, which can echo a
        message. The type is reduced to identifier characters. Raises on failure.
        """
        name = "".join(c for c in exception_type if c.isalnum() or c in "_.")[:80] or "Exception"
        day = self._clock().astimezone(UTC).date().isoformat()
        key = f"alert:internal_error:{name}:{day}"
        if not self._claim(key):
            return "already"
        title = f"{self._organisation}: {_HEADLINES['internal_error']}"
        body = f"Alert: internal_error\n{_EFFECTS['internal_error']}\nException type: {name}"
        try:
            self._transport.notify_staff(title, body)
        except BaseException:
            self._release(key)
            raise
        return "sent"

    def source_requested(self, kind: str, request_id: str) -> None:
        """Alert that an administrator asked for a knowledge source. Raises on failure.

        Sent for every request, not once a day: each one waits for a person. It
        carries the request's id and type only; the link is in the request list.
        """
        title = f"{self._organisation}: a knowledge source was requested"
        body = (
            f"Alert: source_requested\nAn administrator asked to add a {kind.replace('_', ' ')} "
            f"source (request {request_id}). It is in the request list and is not in the "
            "knowledge until you add it to the client's configuration."
        )
        self._transport.notify_staff(title, body)

    def identity_change_requested(self, request_id: str) -> None:
        """Alert that an administrator asked for a new assistant name or icon. Raises on failure.

        Sent for every request: each one waits for a person. It carries the
        request's id only; the new name and icon are in the request list.
        """
        title = f"{self._organisation}: a change to the assistant's name or icon was requested"
        body = (
            f"Alert: identity_change_requested\nAn administrator asked to change the assistant's "
            f"name or icon (request {request_id}). It is in the request list and changes nothing "
            "until you apply it to the client's configuration and run the seed."
        )
        self._transport.notify_staff(title, body)

    def settings_failed(self, version: int, live: int, *, restarted: bool = False) -> bool:
        """Alert that a settings version could not be built; False when it was told already.

        Sent once for each version, whichever worker finds it first: the key is
        claimed in the store. It names the two version numbers only, never a
        setting's value or the build's own error text. ``restarted`` says a
        restart found the version unusable (it no longer validates, or it does
        not build here) and now runs ``live`` instead. Raises on failure.
        """
        key = f"alert:settings_failed:{version}"
        if not self._claim(key):
            return False
        running = f"version {live}" if live else "the settings file"
        if restarted:
            title = f"{self._organisation}: settings version {version} could not be used"
            body = (
                f"Alert: settings_failed\nSettings version {version} could not be used on "
                f"restart, so the service now runs {running} instead. Open the settings "
                "console and publish a fixed version, or restore one."
            )
        else:
            title = f"{self._organisation}: settings version {version} could not be built"
            body = (
                f"Alert: settings_failed\nSettings version {version} was saved, but the "
                f"service could not build it. It is still running on {running}, and nothing "
                "it was doing has changed. Open the settings console, restore "
                f"{running if live else 'an earlier version'} or publish a fixed version."
            )
        try:
            self._transport.notify_staff(title, body)
        except BaseException:
            self._release(key)
            raise
        return True
