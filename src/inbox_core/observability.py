"""Finding out about a bug: JSON log lines with fixed fields, and error tracking without content.

Two parts, both off unless asked for:

**JSON logs.** :class:`JsonLogFormatter` writes one JSON object per line with
fixed fields: ``time`` (UTC), ``level``, ``service``, ``client``, ``logger``,
``event``, ``conversation_id``, ``message_id`` and ``decision``. ``event`` is
the log call's own format string, a fixed phrase, and its arguments are never
read, so a slip that puts text in an argument cannot reach the line. The ids, the decision and a
per-call ``client`` (over the service's own) come only from a call's ``extra``.
An exception adds its type name, never its text or traceback.

**Error tracking.** :func:`init_error_tracking` starts the Sentry SDK when
``INBOX_CORE_SENTRY_DSN`` is set (the DSN is a secret the host reads from
Parameter Store at run time; it is never written in a configuration). A
visitor's words must never leave the service (CONTRIBUTING.md), and the SDK
sends four kinds of them by default, so each is turned off in
:data:`PRIVACY_OPTIONS` or scrubbed from the event:

- request bodies (``data_collection`` collects no body; ``max_request_body_size="never"``),
- stack-frame local variables (``stack_frame_variables`` and ``include_local_variables`` off),
- AI prompts and replies (``gen_ai`` inputs and outputs off, and no auto-enabled
  integration, so none of the OpenAI, LiteLLM or Anthropic integrations is active),
- exception message text (:func:`scrub_event` blanks every exception's value).

Logs reach Sentry Logs through :class:`SentryLogsHandler`, attached to the
``inbox_core`` loggers only and sending the same fixed fields, so a library's
own loggers, such as an HTTP client's that names URLs, never do.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from inbox_core.alerts import OperatorAlerts

__all__ = [
    "DSN_SETTING",
    "LOG_FIELDS",
    "PRIVACY_OPTIONS",
    "JsonLogFormatter",
    "SentryLogsHandler",
    "configure_logging",
    "init_error_tracking",
    "log_fields",
    "report_bug",
    "scrub_event",
]

DSN_SETTING = "INBOX_CORE_SENTRY_DSN"
"""The environment variable holding the error-tracking address."""

LOG_FIELDS: tuple[str, ...] = (
    "time",
    "level",
    "service",
    "client",
    "logger",
    "event",
    "conversation_id",
    "message_id",
    "decision",
)
"""Every key of a JSON log line, in order; ``exc_type`` is added to a line about an exception."""

_EXTRA_FIELDS = ("conversation_id", "message_id", "decision")
_SAFE_VALUE = re.compile(r"[A-Za-z0-9_.:@=+-]{1,80}")

PRIVACY_OPTIONS: dict[str, Any] = {
    "data_collection": {
        "user_info": False,
        "cookies": {"mode": "off"},
        "http_bodies": [],
        "http_headers": {"request": {"mode": "off"}},
        "graphql": {"document": False, "variables": False},
        "url_query_params": {"mode": "off"},
        "gen_ai": {"inputs": False, "outputs": False},
        "database_query_data": False,
        "queues": False,
        "stack_frame_variables": False,
    },
    "max_request_body_size": "never",
    "include_local_variables": False,
    "auto_enabling_integrations": False,
    "max_breadcrumbs": 0,
    "enable_logs": True,
}
"""Sentry SDK options that keep a visitor's words out of an event, asserted by the privacy sweep."""

_LOGGER_ROOT = "inbox_core"


def _safe(value: object) -> str:
    """``value`` as a short identifier, or an empty string when it is anything else."""
    text = str(value)
    return text if _SAFE_VALUE.fullmatch(text) else ""


def log_fields(record: logging.LogRecord, *, service: str, client: str) -> dict[str, Any]:
    """The fixed fields of ``record``: ids from ``extra`` only, the event from the format string."""
    fields: dict[str, Any] = {
        "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
        "level": record.levelname.lower(),
        "service": service,
        "client": _safe(getattr(record, "client", "")) or client,
        "logger": record.name,
        "event": record.msg if isinstance(record.msg, str) else type(record.msg).__name__,
    }
    for name in _EXTRA_FIELDS:
        fields[name] = _safe(getattr(record, name, ""))
    if record.exc_info and record.exc_info[0] is not None:
        fields["exc_type"] = record.exc_info[0].__name__
    return fields


class JsonLogFormatter(logging.Formatter):
    """One JSON object per line with the fixed fields of :data:`LOG_FIELDS`."""

    def __init__(self, *, service: str, client: str = "") -> None:
        super().__init__()
        self._service = service
        self._client = client

    def format(self, record: logging.LogRecord) -> str:
        """The record as a JSON line."""
        return json.dumps(log_fields(record, service=self._service, client=self._client))


class SentryLogsHandler(logging.Handler):
    """Sends a record's fixed fields to Sentry Logs; the body is the event phrase only."""

    def __init__(self, *, service: str, client: str = "", level: int = logging.INFO) -> None:
        super().__init__(level)
        self._service = service
        self._client = client

    def emit(self, record: logging.LogRecord) -> None:
        """Send ``record``; never raises into the caller."""
        if record.name != _LOGGER_ROOT and not record.name.startswith(f"{_LOGGER_ROOT}."):
            return
        try:
            import sentry_sdk

            fields = log_fields(record, service=self._service, client=self._client)
            event = str(fields.pop("event"))
            if record.levelno >= logging.ERROR:
                sentry_sdk.logger.error(event, attributes=fields)
            elif record.levelno >= logging.WARNING:
                sentry_sdk.logger.warning(event, attributes=fields)
            else:
                sentry_sdk.logger.info(event, attributes=fields)
        except Exception:
            self.handleError(record)


def configure_logging(
    *, service: str, client: str = "", env: Mapping[str, str] | None = None
) -> None:
    """Write JSON lines to stderr, and to Sentry Logs too when error tracking is on."""
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLogFormatter(service=service, client=client))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    if env is not None and init_error_tracking(env, service=service):
        logging.getLogger(_LOGGER_ROOT).addHandler(
            SentryLogsHandler(service=service, client=client)
        )


def scrub_event(event: dict[str, Any], hint: object = None) -> dict[str, Any]:
    """``event`` without exception message text, request data, extra data or log messages."""
    for exception in (event.get("exception") or {}).get("values") or []:
        exception["value"] = ""
        for frame in (exception.get("stacktrace") or {}).get("frames") or []:
            frame.pop("vars", None)
    for key in ("request", "extra", "logentry", "message", "user", "breadcrumbs", "contexts"):
        event.pop(key, None)
    return event


def init_error_tracking(
    env: Mapping[str, str], *, service: str, release: str | None = None, transport: Any = None
) -> bool:
    """Start the Sentry SDK when ``INBOX_CORE_SENTRY_DSN`` is set; True when it started.

    Without the address, or without the ``observability`` extra installed, the
    service runs as before and :func:`report_bug` sends nothing. ``transport`` replaces
    the network, for tests.
    """
    dsn = env.get(DSN_SETTING, "").strip()
    if not dsn:
        return False
    try:
        import sentry_sdk
        from sentry_sdk.integrations.logging import LoggingIntegration
    except ImportError:
        logging.getLogger(__name__).warning(
            "%s is set but sentry-sdk is not installed: error tracking is off", DSN_SETTING
        )
        return False
    sentry_sdk.init(
        dsn=dsn,
        release=release,
        transport=transport,
        server_name=service,
        before_send=scrub_event,  # type: ignore[arg-type]
        # The SDK's own log forwarding sends each call's arguments as attributes;
        # SentryLogsHandler sends the fixed fields instead.
        integrations=[LoggingIntegration(level=None, event_level=None, sentry_logs_level=None)],
        **PRIVACY_OPTIONS,
    )
    return True


def report_bug(error: BaseException, alerts: OperatorAlerts | None = None) -> None:
    """Tell error tracking and the operator's alert about an unexpected exception; never raises."""
    try:
        import sentry_sdk

        sentry_sdk.capture_exception(error)
    except Exception:  # noqa: S110 - reporting a bug must not become another one
        pass
    if alerts is not None:
        try:
            alerts.internal_error(type(error).__name__)
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "internal_error alert failed: %s", type(exc).__name__
            )
