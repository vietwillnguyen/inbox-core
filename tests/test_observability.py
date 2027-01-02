"""Bug alerts and error tracking (INC-276): a bug reaches the operator, and no visitor words do.

The ask: an ``internal_error`` operator alert on Discord, Sentry errors with stack traces,
JSON log lines with fixed fields sent to Sentry Logs, and the four Sentry defaults that
would send visitor words turned off and proved in the privacy sweep.
"""

from __future__ import annotations

import json
import logging
import secrets
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sentry_sdk
from sentry_sdk.transport import Transport

from inbox_core.alerts import OperatorAlerts
from inbox_core.crypto import FieldCipher
from inbox_core.handlers import HandlerRegistry
from inbox_core.notify import RecordingTransport
from inbox_core.observability import (
    LOG_FIELDS,
    PRIVACY_OPTIONS,
    JsonLogFormatter,
    SentryLogsHandler,
    init_error_tracking,
    report_bug,
)
from inbox_core.pipeline import AuditRecord, InMemoryAuditSink
from inbox_core.store.memory import InMemoryConversationStore
from inbox_core.testing.fakes import FakeClassifier, RecordingNotifier, RecordingSink, signals
from inbox_core.testing.logs import attached_caplog
from inbox_core.testing.privacy import forbidden_strings
from tests.helpers import message
from tests.test_pipeline import QUESTION, harness
from tests.test_privacy_sweep import CORPUS, Leaky, builder

NOON = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
VISITOR_WORDS = "My son crashed and the brakes you fitted failed on the hill"


class Capture(Transport):
    """A Sentry transport that keeps every envelope's bytes instead of sending them."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[bytes] = []

    def capture_envelope(self, envelope: object) -> None:
        self.sent.append(envelope.serialize())  # type: ignore[attr-defined]

    @property
    def text(self) -> str:
        return b"\n".join(self.sent).decode("utf-8", "replace")


@pytest.fixture
def sentry() -> Iterator[Capture]:
    transport = Capture()
    assert init_error_tracking(
        {"INBOX_CORE_SENTRY_DSN": "https://key@o0.ingest.example.com/1"},
        service="chatwoot",
        transport=transport,
    )
    yield transport
    sentry_sdk.get_client().close()


def alerts(transport: RecordingTransport, clock: list[datetime]) -> OperatorAlerts:
    kept = InMemoryConversationStore(cipher=FieldCipher({"k1": secrets.token_bytes(32)}, "k1"))
    return OperatorAlerts(
        transport,
        organisation="Example Bike Workshop",
        claim=kept.claim_reminder,
        release=kept.release_reminder,
        clock=lambda: clock[0],
    )


class TestInternalErrorAlert:
    def test_announced_in_fixed_phrases_with_the_exception_type_only(self) -> None:
        transport = RecordingTransport()
        assert alerts(transport, [NOON]).internal_error("KeyError") == "sent"
        ((title, body),) = transport.sent
        assert title == "Example Bike Workshop: the service hit a bug"
        assert body.startswith("Alert: internal_error\n")
        assert body.endswith("Exception type: KeyError")

    def test_once_a_day_for_each_exception_type(self) -> None:
        transport = RecordingTransport()
        clock = [NOON]
        sender = alerts(transport, clock)
        assert sender.internal_error("KeyError") == "sent"
        assert sender.internal_error("KeyError") == "already"
        assert sender.internal_error("ValueError") == "sent"
        clock[0] += timedelta(days=1)
        assert sender.internal_error("KeyError") == "sent"
        assert len(transport.sent) == 3

    def test_a_type_name_carrying_text_is_reduced_to_identifier_characters(self) -> None:
        transport = RecordingTransport()
        alerts(transport, [NOON]).internal_error("Oops: my son crashed!")
        assert "my son" not in transport.sent[0][1]
        assert "crashed" in transport.sent[0][1]  # letters survive; spaces and marks do not

    def test_a_failed_send_gives_the_claim_back(self) -> None:
        transport = RecordingTransport(fail=True)
        sender = alerts(transport, [NOON])
        with pytest.raises(ConnectionError):
            sender.internal_error("KeyError")
        transport.fail = False
        assert sender.internal_error("KeyError") == "sent"

    def test_report_bug_swallows_a_failing_alert(self) -> None:
        report_bug(KeyError("x"), alerts(RecordingTransport(fail=True), [NOON]))


class TestJsonLogLine:
    def record(self, **extra: object) -> logging.LogRecord:
        return logging.getLogger("inbox_core.pipeline").makeRecord(
            "inbox_core.pipeline",
            logging.INFO,
            __file__,
            1,
            "message %s on %s: %s",
            ("m-1", "web", VISITOR_WORDS),
            None,
            extra=extra,
        )

    def test_the_line_has_the_fixed_fields_in_order(self) -> None:
        line = JsonLogFormatter(service="chatwoot", client="example").format(
            self.record(conversation_id=42, message_id="m-1", decision="answered")
        )
        fields = json.loads(line)
        assert tuple(fields) == LOG_FIELDS
        assert fields["service"] == "chatwoot"
        assert fields["logger"] == "inbox_core.pipeline"
        assert fields["level"] == "info"
        assert (fields["conversation_id"], fields["message_id"], fields["decision"]) == (
            "42",
            "m-1",
            "answered",
        )
        assert fields["time"].endswith("+00:00")

    def test_arguments_never_reach_the_line_even_when_they_hold_visitor_words(self) -> None:
        line = JsonLogFormatter(service="chatwoot").format(self.record())
        assert "brakes" not in line
        assert json.loads(line)["event"] == "message %s on %s: %s"

    def test_an_id_field_holding_words_is_blanked(self) -> None:
        line = JsonLogFormatter(service="chatwoot").format(self.record(message_id=VISITOR_WORDS))
        assert json.loads(line)["message_id"] == ""

    def test_an_exception_adds_its_type_not_its_text(self) -> None:
        try:
            raise ValueError(VISITOR_WORDS)
        except ValueError as exc:
            record = self.record()
            record.exc_info = (type(exc), exc, exc.__traceback__)
        fields = json.loads(JsonLogFormatter(service="chatwoot").format(record))
        assert fields["exc_type"] == "ValueError"
        assert "brakes" not in json.dumps(fields)


class TestSentryOptions:
    def test_off_without_an_address(self) -> None:
        assert init_error_tracking({}, service="chatwoot") is False
        assert init_error_tracking({"INBOX_CORE_SENTRY_DSN": "  "}, service="chatwoot") is False

    def test_the_four_defaults_that_would_send_visitor_words_are_off(self, sentry: Capture) -> None:
        options = sentry_sdk.get_client().options
        for name, wanted in PRIVACY_OPTIONS.items():
            if name == "data_collection":
                assert {k: options[name][k] for k in wanted} == wanted
            else:
                assert options[name] == wanted, name
        collected = options["data_collection"]
        assert collected["http_bodies"] == []  # request bodies
        assert options["max_request_body_size"] == "never"
        assert collected["stack_frame_variables"] is False  # stack-frame variables
        assert options["include_local_variables"] is False
        assert collected["gen_ai"] == {"inputs": False, "outputs": False}  # AI prompts and replies
        assert options["auto_enabling_integrations"] is False
        assert options["before_send"] is not None  # exception message text, blanked by scrub_event


class TestInThePrivacySweep:
    """What leaves the service when a handler crashes on a visitor's message."""

    def crashing_run(
        self, sentry: Capture, caplog: pytest.LogCaptureFixture
    ) -> tuple[AuditRecord, RecordingTransport, list[str]]:
        caplog.set_level(logging.INFO)
        logs = SentryLogsHandler(service="chatwoot")
        logging.getLogger("inbox_core").addHandler(logs)
        transport = RecordingTransport()
        kept = InMemoryConversationStore(cipher=FieldCipher({"k1": secrets.token_bytes(32)}, "k1"))
        alert = OperatorAlerts(
            transport,
            organisation="Example Bike Workshop",
            claim=kept.claim_reminder,
            release=kept.release_reminder,
        )
        pipeline = builder(HandlerRegistry({"faq": Leaky("raise")}), alerts=alert)(
            RecordingNotifier(), InMemoryAuditSink()
        )
        handler = logging.StreamHandler()
        formatter = JsonLogFormatter(service="chatwoot")
        lines: list[str] = []
        handler.emit = lambda record: lines.append(formatter.format(record))  # type: ignore[method-assign]
        logging.getLogger("inbox_core").addHandler(handler)
        try:
            with attached_caplog(caplog, "inbox_core", "inbox_core.pipeline"):
                crash = next(m for m in CORPUS if m.provider_message_id == "crash")
                record = pipeline.process(crash)
        finally:
            logging.getLogger("inbox_core").removeHandler(handler)
            logging.getLogger("inbox_core").removeHandler(logs)
        sentry_sdk.flush()
        return record, transport, lines

    def test_a_bug_alerts_and_tracks_with_no_visitor_words_anywhere(
        self, sentry: Capture, caplog: pytest.LogCaptureFixture
    ) -> None:
        record, alert, lines = self.crashing_run(sentry, caplog)
        assert record.decision == "handed_off"  # a crashed handler still ends with a person
        assert len(alert.sent) == 1
        assert "Exception type: RuntimeError" in alert.sent[0][1]
        assert '"RuntimeError"' in sentry.text, "no error event was sent; the check is vacuous"
        assert lines, "no JSON line was written; the check is vacuous"
        everything = "\n".join([sentry.text, *lines, *(f"{t}\n{b}" for t, b in alert.sent)])
        leaks = [p for p in forbidden_strings(CORPUS) if p in everything]
        assert leaks == []


class _Down(RecordingSink):
    """A channel whose error carries the visitor's words, as an echoing HTTP client's can."""

    def send_to_public(self, reply: Any) -> str | None:
        raise ConnectionError(VISITOR_WORDS)


class _Forgetful(InMemoryConversationStore):
    def pause_manual(self, conversation_id: int) -> None:
        raise OSError(VISITOR_WORDS)


def _uses_lost(sources: Sequence[str]) -> None:
    raise LookupError(VISITOR_WORDS)


def _delivery(sent: OperatorAlerts) -> None:
    harness(sink=_Down(), alerts=sent).pipeline.process(message(QUESTION))


def _store(sent: OperatorAlerts) -> None:
    h = harness(store=_Forgetful(), alerts=sent)
    h.pipeline.person_replied("web", "conv-1", message().sender_key, message_id="staff-1")


def _best_effort_store(sent: OperatorAlerts) -> None:
    harness(answer_uses=_uses_lost, alerts=sent).pipeline.process(message(QUESTION))


def _notify(sent: OperatorAlerts) -> None:
    h = harness(
        classifier=FakeClassifier(default=signals("refund")),
        notifier=RecordingNotifier(fail=True),
        alerts=sent,
    )
    h.pipeline.process(message("money back"))


@pytest.mark.parametrize(
    ("run", "exception_type"),
    [
        (_delivery, "ConnectionError"),
        (_store, "OSError"),
        (_best_effort_store, "LookupError"),
        (_notify, "ConnectionError"),
    ],
    ids=["delivery", "store", "best-effort store", "notify"],
)
def test_a_caught_failure_reports_a_bug_without_visitor_words(
    sentry: Capture, run: Callable[[OperatorAlerts], None], exception_type: str
) -> None:
    transport = RecordingTransport()
    run(alerts(transport, [NOON]))
    sentry_sdk.flush()
    assert [body.rsplit("\n", 1)[-1] for _, body in transport.sent] == [
        f"Exception type: {exception_type}"
    ]
    assert f'"{exception_type}"' in sentry.text, "no error event was sent"
    everything = "\n".join([sentry.text, *(f"{t}\n{b}" for t, b in transport.sent)])
    assert "brakes" not in everything


class TestSentryLogs:
    def emit(self, name: str, text: str) -> None:
        record = logging.getLogger(name).makeRecord(
            name, logging.INFO, __file__, 1, "request to %s", (text,), None
        )
        SentryLogsHandler(service="chatwoot").emit(record)
        sentry_sdk.flush()

    def test_an_inbox_core_line_is_sent_as_its_fixed_phrase_and_fields(
        self, sentry: Capture
    ) -> None:
        self.emit("inbox_core.pipeline", "ignored-argument")
        assert "request to %s" in sentry.text
        assert '"chatwoot"' in sentry.text
        assert "ignored-argument" not in sentry.text

    def test_a_library_logger_is_never_sent(self, sentry: Capture) -> None:
        # httpx logs the URL it called, which can hold a token.
        self.emit("httpx", "https://host.example/bot-token-123")
        assert "bot-token-123" not in sentry.text
        assert "request to" not in sentry.text


def test_a_call_names_its_own_client_in_the_line() -> None:
    record = logging.getLogger("inbox_core.zalo").makeRecord(
        "inbox_core.zalo",
        logging.INFO,
        __file__,
        1,
        "zalo oa approved client=%s",
        ("e2ebravo",),
        None,
        extra={"client": "e2ebravo"},
    )
    fields = json.loads(JsonLogFormatter(service="zalo", client="").format(record))
    assert (fields["client"], fields["event"]) == ("e2ebravo", "zalo oa approved client=%s")
