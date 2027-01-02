"""The Chatwoot service: the agent-bot webhook and the draft tab, over the core.

:class:`ChatwootService` implements the generated
:class:`inbox_core.chatwoot._service_api.routes.ServiceApi`, so every route,
parameter and model comes from ``openapi.yaml``. :func:`create_app` wires it
into a FastAPI app with the API docs pages switched off and validation errors
answered with a fixed phrase, never an echo of the input.

**Webhook.** Verified (see :mod:`inbox_core.chatwoot.webhook`), answered at
once, and handled on a worker thread: the message is re-fetched from
Chatwoot's API, then a visitor message goes through ``Pipeline.process`` and a
staff reply through ``Pipeline.person_replied``. The handler never answers 429
or 500: Chatwoot retries those and logs the whole payload, visitor text
included, at ``warn`` (``app/jobs/agent_bots/webhook_job.rb``).

**Never left waiting.** Chatwoot's widget shows the visitor a typing
indicator while a conversation is ``pending`` (the bot's queue) and the last
message is the visitor's. A visitor message left for a person therefore
opens the conversation. A person's reply in a ``pending``
conversation opens it too, before the conversation is paused for them; if
Chatwoot will not open it, the reply is retried and never recorded as a pause.
A skipped or dropped message, which needs no reply, changes no status: snoozing
would put the conversation in agents' queues when the visitor writes again, and
resolving would show the visitor a finished conversation and may send a
survey, so the indicator is left until the visitor's next message.

**Machine mail is closed.** Email has no typing indicator and no visitor
watching the conversation, and mail no person wrote (a notification, a
newsletter, an out-of-office reply) would otherwise wait in the bot's queue
until the owner resolves it by hand. So in an email inbox only, a message
dropped as machine mail by its headers
(:data:`inbox_core.channels.email.MACHINE_MAIL_GUARDS`, before any model
call) or skipped by triage as the ``automated`` category gets the label
``automated`` and the conversation is resolved; Chatwoot puts it back in the
bot's queue if the sender writes in it again, and any other outcome for a
message there takes the label off, so it marks only machine mail. Any other
skipped category keeps the rule above. A security notice
(:func:`inbox_core.channels.email.is_security_notice`) is never machine mail
here: the guards and the pipeline hand it to a person quietly, so it is
opened, labelled and assigned as any hand-off is, and its sender gets no reply.
Only a conversation nobody has had is closed: still ``pending`` in Chatwoot,
no public reply by a person there (``first_reply_created_at``), none of the
hand-off labels, and never paused, handed off, left for a person or answered
with a draft a person sent, as the store recorded it. Best effort: a failure
is logged and counted, and the message stays handled. The website chat,
Messenger, Instagram and WhatsApp keep the rule above.

**Back in the bot's queue means the bot's again.** Every pause is recorded
after the conversation left ``pending``: a hand-off opens it before pausing,
and so does a person's reply. A paused conversation that Chatwoot has put back
in ``pending`` was therefore given back to the bot: a visitor wrote after it
was resolved (an agent, an automation, or the visitor ending the chat; Chatwoot
moves that message to the bot's queue), or a person marked it pending. The
service resumes it (``Pipeline.resume``) before processing the message, so the
visitor is answered whichever webhook Chatwoot delivers first. On
``conversation_resolved`` it re-reads the conversation and resumes it too while
Chatwoot says ``resolved`` or ``pending``; a conversation reopened since stays
with whoever has it.

**A hand-off nobody answered.** Every reply staff make reaches this service
(in Chatwoot, or from Meta's apps as an echo) and pauses the conversation for
that person, so the pipeline is built with ``sees_person_replies``: a visitor
writing in a conversation still paused after a hand-off that nobody answered
for ``delivery.reengage_after_hours`` is the assistant's for that message
(see :mod:`inbox_core.pipeline`, "Stepping back in").

**When the core cannot finish.** A ``busy`` or ``incomplete`` message is
retried a few times. If it still did not deliver a holding message (because
the store, the classifier, a model or Chatwoot itself failed), the service
falls back: the client's holding text goes out through a
:class:`inbox_core.delivery.Delivery` as the client's fixed text (sent in
``draft`` mode too, nothing in ``off``, within the caps), at most once per
conversation per process until it is resolved, and the conversation is opened
for a person with a note saying why. Nothing in the fallback carries message
content.

**Draft tab.** See :mod:`inbox_core.chatwoot.tab_auth` for how an agent signs
in. Every action is checked against the session, the action token, the
request's origin, the conversation's inbox as Chatwoot reports it, and the
draft's own state; each refusal is counted by reason.

**A mode per channel and per inbox.** Every message is given the kind of
its inbox's channel (:data:`CHANNEL_KINDS_BY_TYPE`: the website chat,
Messenger, Instagram, WhatsApp, email) and the inbox's id, as Chatwoot's re-fetched
conversation reports them, so the pipeline delivers it under that inbox's mode
(:class:`inbox_core.delivery.DeliveryModes`). The draft tab shows the
conversation's mode and where it was set, and a draft is sent, or refused
because delivery is ``off``, under it. The service-down fallback reads the
inbox and channel from the signed webhook, since Chatwoot may be what failed;
unless the webhook names both, it holds back if any mode anywhere is ``off``.

**Reply windows.** Messenger, Instagram and WhatsApp refuse a reply sent more
than 24 hours after the visitor's last message. Chatwoot knows when that
message arrived and reports whether a reply may still go out (``can_reply``).
A draft is sent with the bot's token, which Chatwoot never tags for Meta's
longer Human Agent window, so when Chatwoot says no the tab refuses the send
up front and tells the reviewer to reply in Chatwoot if the visitor writes
again, instead of sending a message Meta would refuse after the send had
already been recorded. The website widget has no window.
"""

from __future__ import annotations

import hmac
import html
import json
import logging
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from inbox_core.alerts import OperatorAlerts
from inbox_core.approved_answers import STALE_AFTER_DAYS
from inbox_core.approved_service import (
    ANSWER_RULES,
    AnswerNotFoundError,
    AnswerRefusedError,
    ApprovedAnswers,
)
from inbox_core.channels.email import MACHINE_MAIL_GUARDS
from inbox_core.chatwoot._service_api.routes import build_router
from inbox_core.chatwoot.api import ChatwootApi, ChatwootError, ConversationFacts, MessageFacts
from inbox_core.chatwoot.check_names import CHECK_CONTACT_PREFIX, CheckNames
from inbox_core.chatwoot.console import (
    ADMIN_ROLE,
    AuditReader,
    IdentityRequests,
    SourceRequestError,
    SourceRequests,
    identity_view,
    knowledge_view,
    overview_view,
    responses_view,
    trial_view,
    why_view,
)
from inbox_core.chatwoot.email import EmailMessage, read_email
from inbox_core.chatwoot.host_steps import StepFailed
from inbox_core.chatwoot.live import (
    LiveSettings,
    PublishHeld,
    PublishRefused,
    SideChanges,
    stamp_suggestions,
)
from inbox_core.chatwoot.meta import ZALO_CHANNEL, read_message
from inbox_core.chatwoot.model_console import ModelChangeError, ModelConsole
from inbox_core.chatwoot.settings import ChatwootSettings
from inbox_core.chatwoot.tab_auth import (
    AttemptLimiter,
    SessionClaims,
    TabAuthError,
    TabSigner,
    same_origin,
)
from inbox_core.chatwoot.webhook import DeliveryLog, WebhookEvent, check_webhook, classify_event
from inbox_core.config import PERSON_WORDS, ClientConfig, migrate_retired_settings
from inbox_core.delivery import Delivery, DeliveryMode, ModeChoice, ReleaseRefusedError
from inbox_core.handoff import (
    HANDOFF_LABEL,
    REVIEW_LABEL,
    UNAVAILABLE_LABEL,
    HandOffActions,
    HandOffRequest,
)
from inbox_core.knowledge.live import LiveKnowledge
from inbox_core.messages import (
    ChannelExtension,
    IncomingMessage,
    OutboundReply,
    make_sender_key,
)
from inbox_core.observability import report_bug
from inbox_core.on_demand import DraftRefusedError
from inbox_core.pipeline import AuditRecord, Pipeline
from inbox_core.quick_replies import NUMBER_HINT, WELCOME, Tap
from inbox_core.review import (
    DraftContentUnavailableError,
    DraftNotFoundError,
    DraftNotPendingError,
    DraftSendFailedError,
    HeldDraft,
)
from inbox_core.settings_versions import to_toml
from inbox_core.store import ConversationStore
from inbox_core.suggestions import (
    NoHomeError,
    NotWaitingError,
    SuggestionAdmin,
    SuggestionNotFoundError,
    SuggestionRefusedError,
    SuggestionStore,
    SuggestionView,
    SuggestionWriter,
    TrialUnavailableError,
    count_edited_send,
)

__all__ = [
    "CHANNEL",
    "CHANNEL_KINDS_BY_TYPE",
    "ChatwootService",
    "Submit",
    "channel_kind",
    "create_app",
    "thread_submit",
]

logger = logging.getLogger("inbox_core.chatwoot")

CHANNEL = "chatwoot"
MAX_TRIALS_PER_MINUTE = 10
"""How many times a minute Try a message may run: each one calls the model and costs."""
MAX_DRAFT_REQUESTS_PER_MINUTE = 20
"""Presses of Draft a reply a minute, for the whole service: each one is a billed model call."""
SEEN_LABEL = "inbox-core"
"""Put on every conversation the service processes; see ``deploy/chatwoot/seed_account.rb``."""
AUTOMATED_LABEL = "automated"
"""Put on an email conversation closed as machine mail; see ``deploy/chatwoot/seed_account.rb``."""
NOT_HANDLED_NOW = frozenset({"duplicate", "busy", "incomplete"})
"""Decisions that are no outcome for the message itself, so they leave its labels alone."""
AUTOMATED_CATEGORY = "automated"
"""The triage category whose skipped email is machine mail, as the shipped configs name it."""
SUGGESTION_SWEEP_SECONDS = 300.0
"""How often a message's worker also writes the suggestions that have come due."""
SERVICE_DOWN_LABEL = "inbox-core-unavailable"
"""Put on a conversation the service, or Chatwoot's rule, opened when the service could not."""
A_PERSON_HAD_IT_LABELS = frozenset(
    {HANDOFF_LABEL, REVIEW_LABEL, UNAVAILABLE_LABEL, SERVICE_DOWN_LABEL}
)
"""Labels that say a conversation was handed to a person, so it is never closed as machine mail."""
RETRY_DELAYS = (0.5, 1.0, 2.0, 4.0)
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
ASSET_TYPES = {
    "tab.js": "text/javascript; charset=utf-8",
    "draft.js": "text/javascript; charset=utf-8",
    "page-home.js": "text/javascript; charset=utf-8",
    "page-knowledge.js": "text/javascript; charset=utf-8",
    "page-assistant.js": "text/javascript; charset=utf-8",
    "page-who.js": "text/javascript; charset=utf-8",
    "page-channels.js": "text/javascript; charset=utf-8",
    "page-test.js": "text/javascript; charset=utf-8",
    "page-models.js": "text/javascript; charset=utf-8",
    "tab.css": "text/css; charset=utf-8",
    "home-state.js": "text/javascript; charset=utf-8",
    "milo-face.png": "image/png",
    "milo-wave.png": "image/png",
    "milo-clipboard.png": "image/png",
    "milo-thinking.png": "image/png",
}
WINDOWED_CHANNELS = {
    "Channel::FacebookPage": "Messenger",
    "Channel::Instagram": "Instagram",
    "Channel::Whatsapp": "WhatsApp",
}
"""Channel types whose reply window is 24 hours, by the name a reviewer knows them by."""
CHANNEL_KINDS_BY_TYPE = {
    "Channel::WebWidget": "web_widget",
    "Channel::FacebookPage": "messenger",
    "Channel::Instagram": "instagram",
    "Channel::Whatsapp": "whatsapp",
    "Channel::Email": "email",
    ZALO_CHANNEL: "zalo",
}
"""The channel kind a client sets a delivery mode for, by Chatwoot's channel type.

A conversation the Zalo relay (:mod:`inbox_core.zalo`) opened is ``zalo``: it
carries the relay's mark (:func:`inbox_core.chatwoot.meta.channel_of`), so an
API inbox someone else made has no kind. Any other type (SMS, an
unmarked API inbox) has no kind: its messages take their inbox's mode, else the
mode for every channel.
"""


def channel_kind(channel_type: str) -> str:
    """The channel kind of a Chatwoot channel type, or empty when it has none."""
    return CHANNEL_KINDS_BY_TYPE.get(channel_type, "")


Submit = Callable[[Callable[[], None]], None]


def thread_submit(work: Callable[[], None]) -> None:
    """Run ``work`` on its own daemon thread, so the webhook can answer at once."""
    threading.Thread(target=work, daemon=True, name="inbox-core-webhook").start()


def _problem(status: int, error: str) -> JSONResponse:
    return JSONResponse({"error": error}, status_code=status, headers=SECURITY_HEADERS)


def _inbox_choices(chosen: Mapping[str, Any] | None) -> dict[int, bool]:
    """The inboxes a publish turns on or off, by Chatwoot's numeric id."""
    try:
        return {int(k): bool(v) for k, v in (chosen or {}).items()}
    except ValueError:
        raise PublishRefused(
            422,
            "An inbox is named by its number",
            {"problems": ["assistant_inboxes keys are numbers"]},
        ) from None


def _cases(golden_cases: Any) -> list[dict[str, Any]] | None:
    """A draft's golden cases as plain tables; None, for a draft that names none, stays None."""
    return None if golden_cases is None else [dict(case) for case in golden_cases]


class _Refused(Exception):  # noqa: N818 - private control flow, not an error type
    def __init__(self, status: int, error: str, reason: str) -> None:
        super().__init__(reason)
        self.status, self.error, self.reason = status, error, reason


class _Ignored(Exception):  # noqa: N818 - private control flow, not an error type
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ChatwootService:
    """Implements every operation in ``openapi.yaml``."""

    def __init__(
        self,
        *,
        settings: ChatwootSettings,
        config: ClientConfig,
        pipeline: Pipeline,
        store: ConversationStore,
        api: ChatwootApi,
        handoff: HandOffActions,
        fallback_delivery: Delivery,
        source_titles: Mapping[str, str] | None = None,
        audit_reader: AuditReader | None = None,
        operator_alerts: OperatorAlerts | None = None,
        knowledge_status: Path | None = None,
        knowledge_changed: str = "",
        source_requests: SourceRequests | None = None,
        identity_requests: IdentityRequests | None = None,
        model_console: ModelConsole | None = None,
        suggestions: SuggestionStore | None = None,
        suggestion_writer: SuggestionWriter | None = None,
        suggestion_admin: SuggestionAdmin | None = None,
        approved_answers: ApprovedAnswers | None = None,
        knowledge: LiveKnowledge | None = None,
        submit: Submit = thread_submit,
        sleep: Callable[[float], object] = time.sleep,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._settings = settings
        self._config = config
        self._pipeline = pipeline
        self._store = store
        self._api = api
        self._handoff = handoff
        self._fallback = fallback_delivery
        # Kept as given: a live mapping follows the approved answers as they change.
        self._titles: Mapping[str, str] = {} if source_titles is None else source_titles
        self._audit_reader = audit_reader
        self._operator_alerts = operator_alerts
        self._knowledge_status = knowledge_status
        self._knowledge_changed = knowledge_changed
        self._source_requests = source_requests
        self._identity_requests = identity_requests
        self._trials: deque[float] = deque()
        self._draft_requests: deque[float] = deque()
        self._models = model_console or ModelConsole(None, None)
        self._suggestions = suggestions
        self._suggestion_writer = suggestion_writer
        self._suggestion_admin = suggestion_admin
        self._approved = approved_answers
        self._knowledge = knowledge
        self._last_sweep = 0.0
        self._live: LiveSettings | None = None
        self._submit = submit
        self._sleep = sleep
        self._clock = clock
        self._signer = TabSigner(settings.tab_secret, clock=clock)
        self._check_names = CheckNames(settings.tab_secret, clock=clock)
        self._limiter = AttemptLimiter()
        self._deliveries = DeliveryLog()
        self._fell_back: set[int] = set()
        self._lock = threading.Lock()
        self.counts: dict[str, Counter[str]] = {
            "accepted": Counter(),
            "ignored": Counter(),
            "rejected": Counter(),
            "tab_rejected": Counter(),
            "processed": Counter(),
            "suggestions": Counter(),
            "answers": Counter(),
        }

    @property
    def config(self) -> ClientConfig:
        """The client settings this service runs now."""
        return self._config

    def reload(
        self,
        config: ClientConfig,
        fallback: Delivery,
        *,
        source_requests: SourceRequests | None,
        identity_requests: IdentityRequests | None,
        operator_alerts: OperatorAlerts | None,
        suggestions: SuggestionStore | None = None,
        suggestion_writer: SuggestionWriter | None = None,
    ) -> None:
        """Run under new settings: the fallback delivery, and the lists checked against them.

        ``suggestions`` and ``suggestion_writer`` are what the version writes suggested answers
        with, both ``None`` while it has them off: the switch is part of the settings, so a
        publish turns counting and writing on or off together. Everything else the service
        holds (its store, its limits, what it has already told Chatwoot) is kept. Called by
        :class:`LiveSettings` only.
        """
        self._suggestions = suggestions
        self._suggestion_writer = suggestion_writer
        self._config = config
        self._fallback = fallback
        self._operator_alerts = operator_alerts
        self._source_requests = source_requests
        self._identity_requests = identity_requests

    def use_live_settings(self, live: LiveSettings) -> None:
        """Take the settings versions that every message and console read catches up to."""
        self._live = live

    def _catch_up(self) -> None:
        """Run the newest settings version and approved answers, if this worker is behind."""
        if self._live is not None:
            self._live.catch_up()
        if self._knowledge is not None:
            self._knowledge.catch_up()

    def _count(self, kind: str, reason: str) -> None:
        with self._lock:
            self.counts[kind][reason] += 1

    # ---- operations -------------------------------------------------------

    async def health(self, request: Request) -> Any:
        """Liveness and the delivery mode."""
        return {"status": "ok", "mode": self._pipeline.drafts.mode.value}

    async def metrics(self, request: Request) -> Any:
        """Counters by reason. Numbers only."""
        with self._lock:
            return {
                "webhooks_accepted": sum(self.counts["accepted"].values()),
                "webhooks_ignored": dict(self.counts["ignored"]),
                "webhooks_rejected": dict(self.counts["rejected"]),
                "tab_rejected": dict(self.counts["tab_rejected"]),
                "processed": dict(self.counts["processed"]),
                "suggestions": dict(self.counts["suggestions"]),
                "answers": dict(self.counts["answers"]),
            }

    async def receive_webhook(
        self,
        request: Request,
        path_token: str,
        x__chatwoot__signature: str | None,
        x__chatwoot__timestamp: str | None,
        x__chatwoot__delivery: str | None,
        body: Any,
    ) -> Any:
        """Verify, sort and hand a webhook to a worker. Never 429 or 500."""
        try:
            raw = await request.body()
            reason = check_webhook(
                path_token=path_token,
                expected_path_token=self._settings.webhook_path_token,
                secret=self._settings.bot_secret,
                raw_body=raw,
                timestamp=x__chatwoot__timestamp,
                signature=x__chatwoot__signature,
                delivery_id=x__chatwoot__delivery,
                deliveries=self._deliveries,
                now=self._clock,
            )
            if reason is not None:
                self._count("rejected", reason)
                logger.warning("webhook rejected: %s", reason)
                return _problem(401, "not verified")
            payload = json.loads(raw)
            event = classify_event(payload if isinstance(payload, dict) else {})
            if event.account_id is not None and event.account_id != self._settings.account_id:
                self._count("ignored", "another account")
                return {"status": "ignored"}
            if event.kind == "ignored":
                self._count("ignored", event.why_ignored)
                return {"status": "ignored"}
            self._count("accepted", event.kind)
            found = payload.get("content_attributes")
            attributes = found if isinstance(found, dict) else {}
            email = read_email(attributes)
            content = payload.get("content")
            if email is not None and email.text is not None:
                content = email.text
            text, _ = read_message(
                content, attributes, 0, event.channel_type, payload.get("attachments")
            )
            self._submit(lambda: self._handle(event, text, email))
            return {"status": "accepted"}
        except Exception as exc:
            # Answer 200 whatever happened: a 500 makes Chatwoot log the payload.
            self._count("ignored", f"internal error ({type(exc).__name__})")
            logger.error("webhook handling failed: %s", type(exc).__name__)
            return {"status": "ignored"}

    # ---- the worker -------------------------------------------------------

    def _handle(self, event: WebhookEvent, text: str, email: EmailMessage | None = None) -> None:
        try:
            self._handle_event(event, text, email)
        finally:
            self._after_event(event)

    def _after_event(self, event: WebhookEvent) -> None:
        """Writing suggestions waits for the event's own work: a visitor is never kept waiting."""
        try:
            if event.kind == "conversation_resolved":
                self._suggest_after_resolution(event)
            else:
                self._sweep_suggestions()
        except Exception as exc:
            logger.warning("suggestions after an event failed: %s", type(exc).__name__)

    def _handle_event(
        self, event: WebhookEvent, text: str, email: EmailMessage | None = None
    ) -> None:
        self._catch_up()
        if event.kind == "conversation_resolved":
            self._resolved(event)
            return
        conversation_id = event.conversation_id or 0
        record: AuditRecord | None = None
        failure = ""
        for attempt, delay in enumerate((*RETRY_DELAYS, None)):
            try:
                record = self._handle_once(event, text, email)
            except _Refused as refused:
                self._count("rejected", refused.reason)
                logger.warning(
                    "webhook for conversation %s refused after re-fetch: %s",
                    conversation_id,
                    refused.reason,
                )
                return
            except _Ignored as ignored:
                self._count("ignored", ignored.reason)
                logger.info("conversation %s: %s", conversation_id, ignored.reason)
                return
            except Exception as exc:
                failure = f"internal error ({type(exc).__name__})"
                logger.warning(
                    "conversation %s attempt %d failed: %s",
                    conversation_id,
                    attempt + 1,
                    type(exc).__name__,
                    extra={"conversation_id": conversation_id},
                )
                if delay is None:
                    report_bug(exc, self._operator_alerts)
            else:
                if record.decision not in ("busy", "incomplete"):
                    self._count("processed", record.decision)
                    return
                failure = record.reason
            if delay is not None:
                self._sleep(delay)
        self._count("processed", "fallback")
        if event.kind in ("visitor_message", "quick_reply_tap"):
            delivered = record.delivery if record is not None else ""
            self._fall_back(
                conversation_id,
                failure,
                holding_delivered=delivered in ("sent", "held"),
                mode=self._fallback_mode(event),
            )
            if channel_kind(event.channel_type) == "email":
                self._no_longer_machine_mail(conversation_id)

    def _handle_once(
        self, event: WebhookEvent, text: str, email: EmailMessage | None = None
    ) -> AuditRecord:
        conversation_id, message_id = event.conversation_id or 0, event.message_id or 0
        # The signature already proved Chatwoot sent this. Re-reading the
        # conversation (the one read a bot token may make) confirms it is in
        # this account and that the message is not newer than Chatwoot's
        # latest; when it is the latest, Chatwoot's own copy must agree on
        # who sent it and its text is what the core reads.
        conversation = self._api.get_conversation(conversation_id)
        if conversation.account_id != self._settings.account_id:
            raise _Refused(0, "", "another account")
        latest = conversation.latest
        tap = event.kind == "quick_reply_tap"
        if latest is None or message_id > latest.id:
            raise _Refused(0, "", "message not found in Chatwoot")
        attachments = event.attachments
        subject = email.subject if email is not None else ""
        details: ChannelExtension | None = email.details if email is not None else None
        provider_id = str(message_id)
        if tap:
            # The tap is read from the menu this service stored, never from the event's text.
            details, text = self._tap(event, conversation_id)
            provider_id = f"{message_id}:tap"
            attachments = 0
        elif latest is not None and latest.id == message_id:
            self._check_facts(event, latest)
            text = latest.content
            attachments = latest.attachments
            subject, details = latest.subject, latest.email
        if (
            event.kind == "agent_reply"
            and event.echo
            and not text
            and (latest.id != message_id or latest.sender_type == "")
            and channel_kind(conversation.channel) in ("instagram", "messenger")
        ):
            # Meta's echo of something sent from outside Chatwoot that carries no
            # words (a story reply, a shared reel, a photo): nothing shows that a
            # person is answering the visitor, so the bot keeps going. The text is
            # Chatwoot's own when this is its latest message, else the signed
            # body's. WhatsApp keeps its rule: a Business app echo pauses the bot.
            raise _Ignored("an echo with no sender and no text")
        if SEEN_LABEL not in conversation.labels:
            # Marks the conversation as one this service has seen, which is
            # what keeps Chatwoot's service-down rule (opened with no labels)
            # from firing when a person takes it over. Best effort.
            try:
                self._api.add_labels(conversation_id, (SEEN_LABEL,))
            except ChatwootError as exc:
                logger.warning("could not label conversation %s: %s", conversation_id, exc.status)
        contact = conversation.contact_id if conversation.contact_id is not None else "unknown"
        sender_key = make_sender_key(f"chatwoot-contact:{conversation.account_id}:{contact}")
        thread_key = str(conversation_id)
        if event.kind == "agent_reply":
            # Opened first, so a paused conversation is never still pending.
            if conversation.status == "pending":
                self._api.open_conversation(conversation_id)
            return self._pipeline.person_replied(
                CHANNEL,
                thread_key,
                sender_key,
                message_id=str(message_id),
                channel_kind=channel_kind(conversation.channel),
                inbox=str(conversation.inbox_id),
            )
        if conversation.status == "pending":
            self._back_in_the_bots_queue(conversation_id)
        record = self._pipeline.process(
            IncomingMessage(
                channel=CHANNEL,
                thread_key=thread_key,
                provider_message_id=provider_id,
                sender_key=sender_key,
                sender_address=f"chatwoot-conversation:{conversation_id}",
                text=text,
                subject=subject,
                received_at=datetime.fromtimestamp(self._clock(), tz=UTC),
                extension=details,
                attachments=attachments,
                check=conversation.contact_name.startswith(CHECK_CONTACT_PREFIX),
                own_check=self._check_names.proven(conversation.contact_name),
                channel_kind=channel_kind(conversation.channel),
                inbox=str(conversation.inbox_id),
                person_replied=conversation.person_replied,
            )
        )
        if record.decision == "left_for_person" and conversation.status == "pending":
            self._not_left_waiting(conversation_id)
        if channel_kind(conversation.channel) == "email":
            if _machine_mail(record):
                self._close_machine_mail(conversation_id)
            elif record.decision not in NOT_HANDLED_NOW and AUTOMATED_LABEL in conversation.labels:
                self._no_longer_machine_mail(conversation_id)
        return record

    def _tap(self, event: WebhookEvent, conversation_id: int) -> tuple[Tap, str]:
        """The tap a signed update makes on a menu this service posted, and the button's words.

        Refused, and counted, when the message is not a menu of this conversation, the pipeline
        has no quick replies, or none of the submitted values is one the menu offered.
        """
        quick = self._pipeline.quick_replies
        offer = quick.store.offer_by_ref(str(event.message_id)) if quick is not None else None
        stored = self._store.find_conversation(CHANNEL, str(conversation_id))
        if quick is None or offer is None or stored is None or offer.conversation_id != stored.id:
            raise _Refused(0, "", "not a menu this service posted")
        found = quick.tap_of(offer, event.values)
        if found is None:
            raise _Refused(0, "", "a value the menu did not offer")
        return found, dict(offer.items)[found.button_id]

    def _no_longer_machine_mail(self, conversation_id: int) -> None:
        """Take ``automated`` off a conversation whose new message is not machine mail."""
        try:
            self._api.remove_labels(conversation_id, (AUTOMATED_LABEL,))
        except ChatwootError as exc:
            self._count("processed", "machine mail label removal failed")
            logger.warning(
                "could not take the automated label off conversation %s: %s",
                conversation_id,
                exc.status,
            )

    def _close_machine_mail(self, conversation_id: int) -> None:
        """Label and resolve an email conversation nobody has had. Best effort.

        The store is read first and Chatwoot after it, as in
        :meth:`_back_in_the_bots_queue`: a hand-off or a person's reply is
        recorded only after the conversation left ``pending``.
        """
        try:
            if self._pipeline.a_person_had_it(CHANNEL, str(conversation_id)):
                self._count("processed", "machine mail kept: a person had it")
                return
            conversation = self._api.get_conversation(conversation_id)
            if (
                conversation.status != "pending"
                or conversation.person_replied
                or A_PERSON_HAD_IT_LABELS.intersection(conversation.labels)
            ):
                self._count("processed", "machine mail kept: a person had it")
                return
            # Labelled first, so it is findable even if resolving fails.
            self._api.add_labels(conversation_id, (AUTOMATED_LABEL,))
            self._api.resolve_conversation(conversation_id)
        except Exception as exc:
            self._count("processed", "machine mail close failed")
            logger.warning(
                "could not close conversation %s as machine mail: %s",
                conversation_id,
                exc.status if isinstance(exc, ChatwootError) else type(exc).__name__,
            )
            return
        self._count("processed", "machine mail closed")
        logger.info("conversation %s closed as machine mail", conversation_id)

    def _not_left_waiting(self, conversation_id: int) -> None:
        """Open a ``pending`` conversation left for a person. Best effort.

        A ``pending`` conversation whose last message is the visitor's shows
        the visitor a typing indicator in the widget (``ConversationWrap.vue``,
        ``showStatusIndicator``) until its status changes, and stays out of
        agents' open queues.
        """
        try:
            self._api.open_conversation(conversation_id)
        except ChatwootError as exc:
            logger.warning("could not open conversation %s: %s", conversation_id, exc.status)

    def _back_in_the_bots_queue(self, conversation_id: int) -> None:
        """Resume a paused conversation Chatwoot has put back in ``pending``.

        The store is read first and Chatwoot after it: a pause is recorded
        only after the conversation left ``pending``, so a ``pending`` read
        made after the pause was seen is a later decision, not the moment
        before a hand-off opened it.
        """
        if not self._pipeline.is_paused(CHANNEL, str(conversation_id)):
            return
        if self._api.get_conversation(conversation_id).status != "pending":
            return
        self._resume(conversation_id, "requeued")

    def _write_suggestions(self) -> None:
        """Write every suggestion that is due. Best effort: a failure costs nothing but a retry."""
        if self._suggestion_writer is None:
            return
        try:
            for outcome, number in self._suggestion_writer.write_due().outcomes.items():
                with self._lock:
                    self.counts["suggestions"][outcome] += number
        except Exception as exc:
            self._count("suggestions", f"sweep failed ({type(exc).__name__})")
            logger.warning("writing suggestions failed: %s", type(exc).__name__)

    def _sweep_suggestions(self) -> None:
        """Write what has been quiet for a day, at most once in :data:`SUGGESTION_SWEEP_SECONDS`."""
        if self._suggestion_writer is None:
            return
        now = self._clock()
        with self._lock:
            if now - self._last_sweep < SUGGESTION_SWEEP_SECONDS:
                return
            self._last_sweep = now
        # Its own worker: up to 20 model calls must not hold this one.
        self._submit(self._write_suggestions)

    def _suggest_after_resolution(self, event: WebhookEvent) -> None:
        """Mark the resolved conversation's counted reply due now and write what is due."""
        if self._suggestions is None or self._suggestion_writer is None:
            return
        found = self._store.find_conversation(CHANNEL, str(event.conversation_id or 0))
        try:
            if found is not None:
                self._suggestions.mark_resolved(
                    found.id, datetime.fromtimestamp(self._clock(), tz=UTC)
                )
        except Exception as exc:
            logger.warning(
                "conversation %s: not marked resolved (%s)", found and found.id, type(exc).__name__
            )
            report_bug(exc, self._operator_alerts)
            return
        self._submit(self._write_suggestions)

    def _resolved(self, event: WebhookEvent) -> None:
        """A resolved conversation is finished: give it back to the bot.

        The store is read first and Chatwoot after it, as in
        :meth:`_back_in_the_bots_queue`. Chatwoot's own copy decides.
        ``pending`` counts as resolved: the visitor's next message may already
        have put it back in the bot's queue. A conversation reopened since
        stays with whoever has it.
        """
        conversation_id = event.conversation_id or 0
        try:
            paused = self._pipeline.is_paused(CHANNEL, str(conversation_id))
        except Exception as exc:
            self._count("processed", "resume failed")
            logger.error("reading conversation %s failed: %s", conversation_id, type(exc).__name__)
            report_bug(exc, self._operator_alerts)
            return
        if not paused:
            with self._lock:
                self._fell_back.discard(conversation_id)
            self._count("processed", "not resumed")
            return
        try:
            conversation = self._api.get_conversation(conversation_id)
        except ChatwootError as exc:
            self._count("processed", "resume failed")
            logger.warning(
                "could not re-read resolved conversation %s: %s", conversation_id, exc.status
            )
            return
        if conversation.account_id != self._settings.account_id:
            self._count("rejected", "another account")
            logger.warning("resolution of %s refused: another account", conversation_id)
            return
        if conversation.status not in ("resolved", "pending"):
            self._count("ignored", "no longer resolved")
            return
        try:
            resumed = self._resume(conversation_id, "resolved")
        except Exception as exc:
            self._count("processed", "resume failed")
            logger.error("resuming conversation %s failed: %s", conversation_id, type(exc).__name__)
            report_bug(exc, self._operator_alerts)
            return
        self._count("processed", "resumed" if resumed else "not resumed")

    def _resume(self, conversation_id: int, why: str) -> bool:
        """Give the conversation back to the bot; the service-down fallback may run again."""
        with self._lock:
            self._fell_back.discard(conversation_id)
        resumed = self._pipeline.resume(CHANNEL, str(conversation_id))
        if resumed:
            logger.info(
                "conversation resumed: the assistant answers it again",
                extra={"conversation_id": conversation_id, "decision": why},
            )
        return resumed

    @staticmethod
    def _check_facts(event: WebhookEvent, facts: MessageFacts) -> None:
        if facts.private:
            raise _Refused(0, "", "re-fetched message is private")
        if event.kind == "visitor_message":
            if facts.message_type != "incoming" or facts.sender_type != "Contact":
                raise _Refused(0, "", "re-fetched message is not from the visitor")
        elif facts.message_type != "outgoing" or not (
            facts.sender_type == "User" or (facts.sender_type == "" and facts.external_echo)
        ):
            raise _Refused(0, "", "re-fetched message is not from a person")

    def _fallback_mode(self, event: WebhookEvent) -> DeliveryMode:
        """The conversation's mode, from the signed webhook; the strictest unless it names both."""
        if event.inbox_id is None or not event.channel_type:
            return self._pipeline.modes.strictest()
        return self._pipeline.mode_for(channel_kind(event.channel_type), str(event.inbox_id)).mode

    def _fall_back(
        self,
        conversation_id: int,
        failure: str,
        *,
        holding_delivered: bool,
        mode: DeliveryMode | None = None,
    ) -> None:
        """Tell the visitor a person will reply, and open the conversation. Best effort."""
        with self._lock:
            if conversation_id in self._fell_back:
                return
            self._fell_back.add(conversation_id)
        language = self._config.triage.default_language
        text = self._config.holding_text(language)
        if text and not holding_delivered:
            reply = OutboundReply(
                thread_key=str(conversation_id),
                in_reply_to="fallback",
                to_address=f"chatwoot-conversation:{conversation_id}",
                text=text,
                language=language,
                kind="holding",
            )
            try:
                self._fallback.deliver(
                    reply, sender_key=f"fallback-{conversation_id}", fixed_text=True, mode=mode
                )
            except Exception as exc:
                logger.error("fallback holding message failed: %s", type(exc).__name__)
                report_bug(exc, self._operator_alerts)
        request = HandOffRequest(
            purpose="hand_off",
            channel=CHANNEL,
            thread_key=str(conversation_id),
            message_id="fallback",
            conversation_id=None,
            category=self._config.triage.fallback_category,
            tier="needs_admin",
            reason="the assistant could not process this message",
            labels=(HANDOFF_LABEL, SERVICE_DOWN_LABEL),
            note=(
                "inbox-core could not process the latest message, so it was not answered.\n"
                f"Reason: {failure[:120] or 'unknown'}."
            ),
        )
        # The same order as the pipeline's hand-off: open, then assign, so
        # Chatwoot notifies the assignee.
        for step in (
            self._handoff.add_internal_note,
            self._handoff.add_labels,
            self._handoff.open_for_person,
            self._handoff.assign,
        ):
            try:
                step(request)
            except Exception as exc:
                logger.error("fallback hand-off step failed: %s", type(exc).__name__)

    # ---- the draft tab ----------------------------------------------------

    async def draft_tab_page(self, request: Request) -> Any:
        """The tab page, framable only by Chatwoot."""
        page = resources.files("inbox_core.chatwoot").joinpath("static/tab.html").read_text()
        page = page.replace("{{CHATWOOT_ORIGIN}}", html.escape(self._settings.chatwoot_origin))
        return HTMLResponse(page, headers=self._page_headers())

    async def draft_tab_asset(self, request: Request, asset: str) -> Any:
        """The tab's script or stylesheet."""
        media = ASSET_TYPES.get(str(asset))
        if media is None:
            return _problem(404, "no such asset")
        # An allow-listed name only: a binary picture is read as bytes, a script or sheet as text.
        file = resources.files("inbox_core.chatwoot").joinpath(f"static/{asset}")
        body: str | bytes = file.read_bytes() if media == "image/png" else file.read_text()
        return Response(body, media_type=media, headers=self._page_headers())

    def _page_headers(self) -> dict[str, str]:
        policy = (
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "img-src 'self' data:; base-uri 'none'; form-action 'none'; "
            f"frame-ancestors {self._settings.chatwoot_origin}"
        )
        return {**SECURITY_HEADERS, "Content-Security-Policy": policy}

    def _refuse(self, refused: _Refused) -> JSONResponse:
        self._count("tab_rejected", refused.reason)
        logger.warning("draft tab refused: %s", refused.reason)
        return _problem(refused.status, refused.error)

    def _origin(self, request: Request) -> None:
        if not same_origin(request.headers.get("origin"), self._settings.public_origin):
            raise _Refused(403, "cross-origin request", "bad origin")

    def _session(self, request: Request) -> SessionClaims:
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise _Refused(401, "sign in first", "no session")
        try:
            return self._signer.verify_session(token.strip(), account_id=self._settings.account_id)
        except TabAuthError as exc:
            raise _Refused(401, "sign in again", exc.reason) from None

    def _may_see(self, session: SessionClaims, conversation_id: int) -> ConversationFacts:
        """Chatwoot, asked with the bot's token, says which inbox this conversation is in."""
        try:
            conversation = self._api.get_conversation(conversation_id)
        except ChatwootError as exc:
            if exc.status == 404:
                raise _Refused(403, "not your conversation", "unknown conversation") from None
            raise _Refused(502, "Chatwoot is unavailable", "chatwoot unavailable") from None
        if conversation.account_id != session.account_id:
            raise _Refused(403, "not your conversation", "another account")
        if conversation.inbox_id not in session.inbox_ids:
            raise _Refused(403, "not your conversation", "inbox not allowed")
        return conversation

    @staticmethod
    def _reply_window_open(conversation: ConversationFacts) -> None:
        """Refuse a send Chatwoot says the channel would no longer accept."""
        if conversation.can_reply:
            return
        name = WINDOWED_CHANNELS.get(conversation.channel)
        limit = (
            f"{name} only accepts a reply within 24 hours of the visitor's last message"
            if name
            else "This channel only accepts a reply for a limited time after the "
            "visitor's last message"
        )
        remedy = (
            "A person can still send an approved template message from Chatwoot, "
            "or reply there if the visitor writes again."
            if conversation.channel == "Channel::Whatsapp"
            else "If the visitor writes again, reply in Chatwoot."
        )
        raise _Refused(
            409,
            f"{limit}, and that time has passed. Nothing was sent. {remedy}",
            "outside the reply window",
        )

    def _draft_in(self, conversation_id: int, draft_id: int) -> HeldDraft:
        try:
            draft = self._pipeline.drafts.get(draft_id)
        except DraftNotFoundError:
            raise _Refused(404, "no such draft", "unknown draft") from None
        except DraftNotPendingError:
            raise _Refused(409, "this draft was already dealt with", "draft not pending") from None
        except DraftContentUnavailableError:
            raise _Refused(409, "this draft's text is gone", "draft content gone") from None
        if draft.channel != CHANNEL or draft.thread_key != str(conversation_id):
            raise _Refused(404, "no such draft", "draft in another conversation")
        return draft

    # ---- the console ------------------------------------------------------

    async def _administrator(self, request: Request) -> SessionClaims:
        """The session, if Chatwoot said at sign-in that this agent administers the account.

        A console read shows the settings this worker runs, so it first catches up
        to the newest version; a rebuild is blocking work, so it runs in the pool.
        """
        session = self._session(request)
        if not session.administrator:
            raise _Refused(403, "only administrators may open this", "not an administrator")
        await run_in_threadpool(self._catch_up)
        return session

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self._clock(), tz=UTC)

    async def why_this_reply(self, request: Request, conversation_id: int) -> Any:
        """How this conversation's recent messages were handled, from the audit record."""
        try:
            session = self._session(request)
            return await run_in_threadpool(self._why, session, int(conversation_id))
        except _Refused as refused:
            return self._refuse(refused)

    def _why(self, session: SessionClaims, conversation_id: int) -> Any:
        self._may_see(session, conversation_id)
        return why_view(
            self._audit_reader,
            channel=CHANNEL,
            thread_key=str(conversation_id),
            titles=self._titles,
        )

    async def assistant_overview(self, request: Request) -> Any:
        """Channels with their delivery mode, and the last seven days' figures."""
        try:
            session = await self._administrator(request)
            return await run_in_threadpool(
                overview_view,
                self._audit_reader,
                inboxes=session.inbox_info,
                mode_for=lambda kind, inbox: self._pipeline.drafts.mode_for(kind, inbox),
                kind_of=channel_kind,
                outcomes=self._store.review_outcomes_between,
                gaps=self._gap_figures if self._suggestion_writer is not None else None,
                now=self._now(),
            )
        except _Refused as refused:
            return self._refuse(refused)

    def _gap_figures(self, since: datetime, until: datetime) -> dict[str, int | None]:
        """Gaps found, closed and waiting, and sent replies that cited an approved answer.

        The last is ``None`` in a service that keeps no approved answers.
        """
        console = self._suggestion_console()
        found = console.activity(since, until)
        approved = self._approved
        return {
            "found": found.found,
            "closed": found.closed,
            "waiting": found.waiting,
            "used": approved.cited_since(since) if approved is not None else None,
        }

    async def sync_knowledge_sources(self, request: Request) -> Any:
        """The running version's knowledge sources, for the nightly sync's read key."""
        expected = self._settings.sync_read_key
        if not expected:
            return _problem(404, "this service offers no source list")
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(
            token.strip().encode(), expected.encode()
        ):
            self._count("tab_rejected", "sync read key")
            return _problem(401, "the read key is missing or wrong")
        try:
            live = self._live_settings()
            version = await run_in_threadpool(live.view)
        except _Refused as refused:
            return self._refuse(refused)
        table = version["settings"].get("knowledge")
        sources = table.get("sources") if isinstance(table, Mapping) else None
        return JSONResponse(
            {
                "version": version["version"],
                "sources": [dict(entry) for entry in sources or []],
            },
            headers=SECURITY_HEADERS,
        )

    async def assistant_knowledge(self, request: Request) -> Any:
        """Each knowledge source with its last sync, and the sources requested but not added yet."""
        try:
            await self._administrator(request)
            view = await run_in_threadpool(
                knowledge_view,
                self._config.knowledge.sources,
                self._knowledge_status,
                self._source_requests,
                now=self._now(),
                operator_alerted=self._operator_alerts is not None,
                live_entries=(
                    self._knowledge.source_counts(self._config.knowledge.sources)
                    if self._knowledge is not None
                    else None
                ),
                changed_at=self._knowledge_changed,
            )
            return {**view, "sync_reads_console": bool(self._settings.sync_read_key)}
        except _Refused as refused:
            return self._refuse(refused)

    # ---- settings, changed while the service runs -------------------------------------

    def _live_settings(self) -> LiveSettings:
        if self._live is None:
            raise _Refused(503, "this service keeps no settings versions", "no versions")
        return self._live

    @staticmethod
    def _settings_refusal(refused: PublishRefused) -> JSONResponse:
        return JSONResponse(
            {"error": refused.error, **refused.data},
            status_code=refused.status,
            headers=SECURITY_HEADERS,
        )

    @staticmethod
    def _settings_held(held: PublishHeld) -> JSONResponse:
        """202: nothing saved yet; the same request is saved once ``golden_run`` passes."""
        return JSONResponse(
            {"held": True, "golden_run": held.run, "report": held.report.as_data()},
            status_code=202,
            headers=SECURITY_HEADERS,
        )

    async def settings_live(self, request: Request) -> Any:
        """The settings the service runs now, and which version they are."""
        try:
            await self._administrator(request)
            live = self._live_settings()

            def read() -> dict[str, Any]:
                return {
                    **live.view(),
                    "quick_reply_entries": self._quick_reply_entries(live),
                    "quick_reply_texts": {
                        "person": dict(PERSON_WORDS),
                        "number_hint": dict(NUMBER_HINT),
                        "welcome": dict(WELCOME),
                    },
                }

            return await run_in_threadpool(read)
        except _Refused as refused:
            return self._refuse(refused)

    async def settings_chatwoot(self, request: Request) -> Any:
        """Where the assistant answers, the bot's name, and which secrets are set."""
        try:
            await self._administrator(request)
            side = await run_in_threadpool(self._live_settings().chatwoot_view)
            inboxes = [{**row, "kind": channel_kind(row["channel"])} for row in side["inboxes"]]
            return {**side, "account": self._settings.account_id, "inboxes": inboxes}
        except _Refused as refused:
            return self._refuse(refused)

    async def settings_routes(self, request: Request) -> Any:
        """Who Chatwoot's automation rules give each Who answers row's hand-offs to."""
        try:
            await self._administrator(request)
            return await run_in_threadpool(self._live_settings().routes_view)
        except _Refused as refused:
            return self._refuse(refused)

    async def add_route(self, request: Request, body: Any) -> Any:
        """Make the Chatwoot automation rule that assigns one row's hand-offs."""
        try:
            self._origin(request)
            await self._administrator(request)
            live = self._live_settings()
            try:
                return await run_in_threadpool(
                    live.add_route, body.label, body.name, body.assignee_kind
                )
            except StepFailed as failed:
                return _problem(409, failed.reason)
        except _Refused as refused:
            return self._refuse(refused)

    def _quick_reply_entries(self, live: LiveSettings) -> list[dict[str, Any]]:
        """The knowledge entries a button may point at, with each one's replies, read-only."""
        quick = self._pipeline.quick_replies
        if quick is None:
            return []
        today = self._now().astimezone(live.config.delivery.zone).date()
        return [
            {
                "id": entry.id,
                "title": entry.title,
                "current": entry.is_current(today),
                "expires": entry.expires.isoformat() if entry.expires else None,
                "replies": dict(entry.replies),
            }
            for entry in quick.entries().values()
        ]

    async def settings_versions(self, request: Request) -> Any:
        """Every saved version: who, when, the note, where from and the settings it changed."""
        try:
            await self._administrator(request)
            live = self._live_settings()
            return {"versions": await run_in_threadpool(live.versions)}
        except _Refused as refused:
            return self._refuse(refused)

    async def settings_version(self, request: Request, version: int) -> Any:
        """One version with its settings and golden cases."""
        try:
            await self._administrator(request)
            found = await run_in_threadpool(self._live_settings().get, int(version))
            if found is None:
                raise _Refused(404, "There is no such version", "no such version")
            return {
                "version": found.number,
                "settings": migrate_retired_settings(found.mapping),
                "golden_cases": [dict(case) for case in found.golden],
                "author": found.author,
                "at": found.created_at.isoformat(),
                "note": found.note,
                "source": found.source,
                "changed": list(found.changed),
            }
        except _Refused as refused:
            return self._refuse(refused)

    async def settings_export(self, request: Request, version: int) -> Any:
        """One version as a TOML document, the form the client file is written in."""
        try:
            await self._administrator(request)
            found = await run_in_threadpool(self._live_settings().get, int(version))
            if found is None:
                raise _Refused(404, "There is no such version", "no such version")
            return Response(
                to_toml(found.mapping),
                media_type="application/toml",
                headers={
                    **SECURITY_HEADERS,
                    "Content-Disposition": f'attachment; filename="client-v{found.number}.toml"',
                },
            )
        except _Refused as refused:
            return self._refuse(refused)

    async def check_settings(self, request: Request, body: Any) -> Any:
        """Run the checks on a draft, saving nothing; start the golden-set test if asked."""
        try:
            self._origin(request)
            await self._administrator(request)
            live = self._live_settings()
            cases = _cases(body.golden_cases)
            typed = dict(body.secrets or {})

            def checked() -> Any:
                with live.typing(typed):
                    return (
                        live.check(dict(body.settings), golden_cases=cases),
                        live.digest(dict(body.settings), golden_cases=cases),
                    )

            report, digest = await run_in_threadpool(checked)
            data = report.as_data()
            data["digest"] = digest
            code = next(c for c in data["checks"] if c["name"] == "code")
            if body.golden and code["status"] == "passed":
                try:

                    def started() -> Any:
                        with live.typing(typed):
                            return live.start_golden(
                                dict(body.settings), golden_cases=cases, report=report
                            )

                    data["golden_run"] = await run_in_threadpool(started)
                except PublishRefused as refused:
                    # The checks above were paid for; the refusal carries them beside the run.
                    return self._settings_refusal(
                        PublishRefused(refused.status, refused.error, {**data, **refused.data})
                    )
                data["checks"] = [c for c in data["checks"] if c["name"] != "golden_set"]
            return data
        except _Refused as refused:
            return self._refuse(refused)

    async def settings_golden(self, request: Request, run: str) -> Any:
        """The state and result of a golden-set test started by a check, publish or restore."""
        try:
            await self._administrator(request)
            found = await run_in_threadpool(self._live_settings().golden_run, str(run))
            if found is None:
                raise _Refused(404, "There is no such test run", "no such golden run")
            return found
        except _Refused as refused:
            return self._refuse(refused)

    async def settings_tests(self, request: Request) -> Any:
        """The newest finished test run, kept by the service, and the running tests' digest."""
        try:
            await self._administrator(request)
            return await run_in_threadpool(self._live_settings().last_tests)
        except _Refused as refused:
            return self._refuse(refused)

    async def try_settings(self, request: Request, body: Any) -> Any:
        """Run a typed message through a draft as a dry run, sending and keeping nothing."""
        try:
            self._origin(request)
            session = await self._administrator(request)
            text = str(body.text)
            if not text.strip():
                raise _Refused(400, "Type a message to try", "empty trial")
            kind, inbox = "", ""
            if body.inbox_id is not None:
                listed = {i: channel_type for i, channel_type, _ in session.inbox_info}
                if int(body.inbox_id) not in listed:
                    raise _Refused(400, "That is not one of your inboxes", "trial inbox")
                kind, inbox = channel_kind(listed[int(body.inbox_id)]), str(int(body.inbox_id))
            if not self._trial_allowed():
                raise _Refused(429, "Too many trials this minute; wait a little", "trial rate")
            live = self._live_settings()
            try:

                def tried() -> Any:
                    with live.typing(dict(body.secrets or {})):
                        return live.try_message(
                            dict(body.settings), text, channel_kind=kind, inbox=inbox
                        )

                trial, origin = await run_in_threadpool(tried)
            except PublishRefused as refused:
                return self._settings_refusal(refused)
            return trial_view(trial, titles=self._titles, mode_origin_text=origin)
        except _Refused as refused:
            return self._refuse(refused)

    async def save_settings(self, request: Request, body: Any) -> Any:
        """Check a draft and save it as the next version and run it now, or hold it.

        A draft that lets the assistant answer more is held (202) until a
        golden-set run of it passes.
        """
        try:
            self._origin(request)
            session = await self._administrator(request)
            live = self._live_settings()
            # The confirmation is stamped here, from the signed-in session and the clock: a
            # draft cannot name another person or a time.
            settings = stamp_suggestions(
                body.settings,
                live=live.config,
                confirmed=bool(body.suggestions_confirmed),
                by=session.reviewer,
                at=self._now().isoformat(timespec="seconds"),
            )
            try:
                saved, report, running = await run_in_threadpool(
                    lambda: live.save(
                        settings,
                        base=int(body.base),
                        author=session.reviewer,
                        note=body.note or "",
                        golden_cases=_cases(body.golden_cases),
                        side=SideChanges(
                            inboxes=_inbox_choices(body.assistant_inboxes),
                            secrets=dict(body.secrets or {}),
                        ),
                    )
                )
            except PublishHeld as held:
                return self._settings_held(held)
            except PublishRefused as refused:
                return self._settings_refusal(refused)
            return self._published(saved, report.as_data(), running)
        except _Refused as refused:
            return self._refuse(refused)

    async def restore_settings(self, request: Request, body: Any) -> Any:
        """Publish an earlier version's settings again as a new version."""
        try:
            self._origin(request)
            session = await self._administrator(request)
            live = self._live_settings()
            try:
                saved, report, running = await run_in_threadpool(
                    lambda: live.restore(
                        int(body.version),
                        base=int(body.base),
                        author=session.reviewer,
                        note=body.note or "",
                    )
                )
            except PublishHeld as held:
                return self._settings_held(held)
            except PublishRefused as refused:
                return self._settings_refusal(refused)
            return self._published(saved, report.as_data(), running)
        except _Refused as refused:
            return self._refuse(refused)

    @staticmethod
    def _published(saved: Any, report: Mapping[str, Any], running: bool) -> dict[str, Any]:
        return {
            "version": saved.number,
            "running": running,
            "changed": list(saved.changed),
            "source": saved.source,
            "report": dict(report),
        }

    async def assistant_models(self, request: Request) -> Any:
        """The model routes in order, spend against the cap and each key's tier."""
        try:
            await self._administrator(request)
            return await run_in_threadpool(self._models.view, self._now())
        except _Refused as refused:
            return self._refuse(refused)

    async def reorder_model_routes(self, request: Request, body: Any) -> Any:
        """Write a new route order to the secret store; the host applies it."""
        try:
            self._origin(request)
            session = await self._administrator(request)
            return await run_in_threadpool(
                self._model_change,
                self._models.reorder,
                [route.root for route in body.routes],
                by=session.reviewer,
                now=self._now(),
            )
        except _Refused as refused:
            return self._refuse(refused)

    async def replace_model_key(self, request: Request, body: Any) -> Any:
        """Write one route's key to the secret store once; only its last four are returned."""
        try:
            self._origin(request)
            session = await self._administrator(request)
            return await run_in_threadpool(
                self._model_change,
                self._models.replace_key,
                body.route,
                body.key,
                tier=body.tier,
                expires=body.expires or "",
                by=session.reviewer,
                now=self._now(),
            )
        except _Refused as refused:
            return self._refuse(refused)

    @staticmethod
    def _model_change(change: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        try:
            return change(*args, **kwargs)
        except ModelChangeError as exc:
            return _problem(exc.status, exc.error)

    def _tell_operator(self, recorded: Mapping[str, Any]) -> None:
        """Best effort: the request is kept whether or not the alert goes out."""
        if self._operator_alerts is None:
            return
        try:
            self._operator_alerts.source_requested(str(recorded["type"]), str(recorded["id"]))
        except Exception as exc:
            logger.warning("source request alert failed: %s", type(exc).__name__)

    async def request_knowledge_source(self, request: Request, body: Any) -> Any:
        """Record a link an administrator wants added as a source; nothing is fetched."""
        try:
            self._origin(request)
            session = await self._administrator(request)
            if self._source_requests is None:
                raise _Refused(503, "this service keeps no list of requested sources", "no queue")
            try:
                recorded = await run_in_threadpool(
                    self._source_requests.add,
                    str(body.link),
                    by=session.reviewer,
                    now=self._now(),
                )
            except SourceRequestError as exc:
                raise _Refused(exc.status, exc.error, "source request refused") from None
            await run_in_threadpool(self._tell_operator, recorded)
            return recorded
        except _Refused as refused:
            return self._refuse(refused)

    async def assistant_responses(self, request: Request) -> Any:
        """Who answers what, the money rules, tone, fixed replies and disclosure: read-only."""
        try:
            await self._administrator(request)
            return await run_in_threadpool(responses_view, self._config)
        except _Refused as refused:
            return self._refuse(refused)

    def _trial_allowed(self) -> bool:
        """At most :data:`MAX_TRIALS_PER_MINUTE` trials a minute: each one calls the model."""
        now = self._clock()
        with self._lock:
            while self._trials and self._trials[0] <= now - 60:
                self._trials.popleft()
            if len(self._trials) >= MAX_TRIALS_PER_MINUTE:
                return False
            self._trials.append(now)
            return True

    async def try_message(self, request: Request, body: Any) -> Any:
        """Run a typed message through the pipeline as a dry run, sending and keeping nothing."""
        try:
            self._origin(request)
            session = await self._administrator(request)
            text = str(body.text)
            if not text.strip():
                raise _Refused(400, "Type a message to try", "empty trial")
            kind, inbox = "", ""
            if body.inbox_id is not None:
                listed = {i: channel_type for i, channel_type, _ in session.inbox_info}
                if int(body.inbox_id) not in listed:
                    raise _Refused(400, "That is not one of your inboxes", "trial inbox")
                kind, inbox = channel_kind(listed[int(body.inbox_id)]), str(int(body.inbox_id))
            if not self._trial_allowed():
                raise _Refused(429, "Too many trials this minute; wait a little", "trial rate")
            trial = await run_in_threadpool(
                self._pipeline.try_message, text, channel_kind=kind, inbox=inbox
            )
            return trial_view(
                trial,
                titles=self._titles,
                mode_origin_text=self._pipeline.mode_for(kind, inbox).origin(),
            )
        except _Refused as refused:
            return self._refuse(refused)

    # ---- suggested answers ------------------------------------------------

    def _suggestion_console(self) -> SuggestionAdmin:
        if self._suggestion_admin is None:
            raise _Refused(503, "this service keeps no suggestions", "no suggestions")
        return self._suggestion_admin

    def _suggestion_view(self, view: SuggestionView) -> dict[str, Any]:
        """One suggestion as the console reads it. Its text is the only content in it."""
        found = self._store.get_conversation(view.conversation_id)
        thread = int(found.thread_key) if found is not None and found.thread_key.isdigit() else None
        data: dict[str, Any] = {
            "id": view.id,
            "status": view.status,
            "trigger": view.trigger,
            "asked": view.asked_count,
            "conversation": thread,
            "written_at": (view.written_at or view.created_at).replace(tzinfo=UTC).isoformat(),
            "decided_at": view.decided_at.replace(tzinfo=UTC).isoformat()
            if view.decided_at
            else None,
            "decided_by": view.decided_by,
            "reject_reason": view.reject_reason,
            "similar_entry": view.similar_entry,
            "similar_title": self._titles.get(view.similar_entry) if view.similar_entry else None,
            "fact": view.fact_change if view.fact_change in ("added", "corrected") else None,
            "language": view.language,
            "expires_on": view.expires_on.isoformat() if view.expires_on else None,
            "title": view.title,
            "keywords": list(view.keywords),
            "answer": view.answer,
        }
        return data

    @staticmethod
    def _suggestion_refusal(exc: Exception) -> _Refused:
        if isinstance(exc, SuggestionNotFoundError):
            return _Refused(404, "There is no such suggestion", "no such suggestion")
        if isinstance(exc, NotWaitingError):
            return _Refused(409, "This suggestion was already dealt with", "suggestion decided")
        if isinstance(exc, NoHomeError):
            return _Refused(
                409, "Approved answers have no home yet, so nothing can be approved", "no home"
            )
        if isinstance(exc, SuggestionRefusedError):
            say = ANSWER_RULES.get(exc.rule, f"The text failed a check: {exc.rule}")
            return _Refused(422, say, f"suggestion {exc.rule}")
        if isinstance(exc, TrialUnavailableError):
            return _Refused(503, "This service cannot try an answer", "no trial")
        raise exc

    async def list_suggestions(self, request: Request, status: Any = None) -> Any:
        """Suggested answers for an administrator to review."""
        try:
            await self._administrator(request)
            console = self._suggestion_console()
            wanted = None if status is None else str(getattr(status, "value", status))
            if wanted not in (None, "waiting", "approved", "rejected"):
                raise _Refused(400, "That is not a state a suggestion has", "suggestion state")

            def read() -> dict[str, Any]:
                views = console.list(wanted)  # type: ignore[arg-type]
                return {
                    "suggestions": [self._suggestion_view(v) for v in views],
                    "can_approve": console.can_approve,
                    "written": self._suggestion_writer is not None,
                }

            return await run_in_threadpool(read)
        except _Refused as refused:
            return self._refuse(refused)

    async def _decide_suggestion(
        self, request: Request, act: Callable[[SuggestionAdmin, SessionClaims], SuggestionView]
    ) -> Any:
        try:
            self._origin(request)
            session = await self._administrator(request)
            console = self._suggestion_console()
            try:
                view = await run_in_threadpool(act, console, session)
            except (
                SuggestionNotFoundError,
                NotWaitingError,
                NoHomeError,
                SuggestionRefusedError,
            ) as exc:
                raise self._suggestion_refusal(exc) from None
            self._count("suggestions", f"{view.status} by administrator")
            return self._suggestion_view(view)
        except _Refused as refused:
            return self._refuse(refused)

    async def edit_suggestion(self, request: Request, suggestion_id: int, body: Any) -> Any:
        """Rewrite a waiting suggestion; it passes the checks again."""
        return await self._decide_suggestion(
            request,
            lambda console, session: console.edit(
                int(suggestion_id),
                title=str(body.title),
                keywords=[str(k.root if hasattr(k, "root") else k) for k in body.keywords],
                answer=str(body.answer),
                by=session.reviewer,
            ),
        )

    async def approve_suggestion(self, request: Request, suggestion_id: int) -> Any:
        """Approve a waiting suggestion into the approved answers."""
        return await self._decide_suggestion(
            request,
            lambda console, session: console.approve(int(suggestion_id), by=session.reviewer),
        )

    async def reject_suggestion(self, request: Request, suggestion_id: int, body: Any) -> Any:
        """Reject a waiting suggestion for one of three reasons."""
        return await self._decide_suggestion(
            request,
            lambda console, session: console.reject(
                int(suggestion_id), reason=str(body.reason), by=session.reviewer
            ),
        )

    async def try_suggestion(self, request: Request, suggestion_id: int) -> Any:
        """Answer a waiting suggestion's question with its entry added, sending nothing."""
        try:
            self._origin(request)
            await self._administrator(request)
            console = self._suggestion_console()
            if not self._trial_allowed():
                raise _Refused(429, "Too many trials this minute; wait a little", "trial rate")
            try:
                found = await run_in_threadpool(console.trial, int(suggestion_id))
            except (SuggestionNotFoundError, NotWaitingError, TrialUnavailableError) as exc:
                raise self._suggestion_refusal(exc) from None
            return {
                "reply": found.reply,
                "handed_off": found.handed_off,
                "reason": found.reason,
                "cited": list(found.cited),
            }
        except _Refused as refused:
            return self._refuse(refused)

    # ---- approved answers -------------------------------------------------

    def _answers(self) -> ApprovedAnswers:
        if self._approved is None:
            raise _Refused(503, "this service keeps no approved answers", "no answers")
        return self._approved

    @staticmethod
    def _answer_refusal(exc: Exception) -> _Refused:
        if isinstance(exc, AnswerNotFoundError):
            return _Refused(404, "There is no such answer or version", "no such answer")
        if isinstance(exc, AnswerRefusedError):
            say = ANSWER_RULES.get(exc.rule, exc.rule)
            return _Refused(422, say, f"answer {exc.rule}")
        raise exc

    async def list_answers(self, request: Request) -> Any:
        """The approved answers with how they have been used, and which are stale or expired."""
        try:
            await self._administrator(request)
            answers = self._answers()

            def read() -> dict[str, Any]:
                found = answers.overview()
                return {
                    "version": found.version,
                    "answers": [answers.as_data(row) for row in found.rows],
                    "stale_after_days": STALE_AFTER_DAYS,
                    "cited_7_days": found.cited_7_days,
                    "file_answers": [answers.file_data(row) for row in answers.file_answers()],
                }

            return await run_in_threadpool(read)
        except _Refused as refused:
            return self._refuse(refused)

    async def _change_answers(
        self, request: Request, act: Callable[[ApprovedAnswers, str], Any], counted: str
    ) -> Any:
        try:
            self._origin(request)
            session = await self._administrator(request)
            answers = self._answers()
            try:
                done = await run_in_threadpool(act, answers, session.reviewer)
            except (AnswerNotFoundError, AnswerRefusedError) as exc:
                raise self._answer_refusal(exc) from None
            self._count("answers", counted)
            return done
        except _Refused as refused:
            return self._refuse(refused)

    def _answer_data(self, answers: ApprovedAnswers, found: Any) -> dict[str, Any]:
        row = next(r for r in answers.overview().rows if r.answer.id == found.id)
        return answers.as_data(row)

    async def add_answer(self, request: Request, body: Any) -> Any:
        """Add an answer by hand, after the checks."""
        return await self._change_answers(
            request,
            lambda answers, by: self._answer_data(
                answers,
                answers.add(
                    title=str(body.title),
                    keywords=[str(k.root if hasattr(k, "root") else k) for k in body.keywords],
                    text=str(body.answer),
                    expires=body.expires_on,
                    by=by,
                ),
            ),
            "added by administrator",
        )

    async def edit_answer(self, request: Request, answer_id: str, body: Any) -> Any:
        """Rewrite an approved answer; it passes the checks again."""
        return await self._change_answers(
            request,
            lambda answers, by: self._answer_data(
                answers,
                answers.edit(
                    str(answer_id),
                    title=str(body.title),
                    keywords=[str(k.root if hasattr(k, "root") else k) for k in body.keywords],
                    text=str(body.answer),
                    expires=body.expires_on,
                    by=by,
                ),
            ),
            "edited by administrator",
        )

    async def remove_answer(self, request: Request, answer_id: str) -> Any:
        """Remove an approved answer; the version before it keeps it, to restore."""

        def act(answers: ApprovedAnswers, by: str) -> dict[str, Any]:
            answers.remove(str(answer_id), by=by)
            return {"removed": str(answer_id)}

        return await self._change_answers(request, act, "removed by administrator")

    def _file_answer_data(self, answers: ApprovedAnswers, file_id: str) -> dict[str, Any]:
        row = next(r for r in answers.file_answers() if r.entry.id == file_id)
        return answers.file_data(row)

    async def edit_file_answer(self, request: Request, file_id: str, body: Any) -> Any:
        """Save the console's version of a hand-written answer; the file is not written."""

        def act(answers: ApprovedAnswers, by: str) -> dict[str, Any]:
            answers.edit_file(
                str(file_id),
                title=str(body.title),
                keywords=[str(k.root if hasattr(k, "root") else k) for k in body.keywords],
                text=str(body.answer),
                expires=body.expires_on,
                by=by,
            )
            return self._file_answer_data(answers, str(file_id))

        return await self._change_answers(request, act, "file answer edited by administrator")

    async def remove_file_answer(self, request: Request, file_id: str) -> Any:
        """Leave a hand-written answer out of what the assistant reads."""

        def act(answers: ApprovedAnswers, by: str) -> dict[str, Any]:
            answers.hide_file(str(file_id), by=by)
            return self._file_answer_data(answers, str(file_id))

        return await self._change_answers(request, act, "file answer removed by administrator")

    async def use_file_answer(self, request: Request, file_id: str) -> Any:
        """Drop the console's version of a hand-written answer."""

        def act(answers: ApprovedAnswers, by: str) -> dict[str, Any]:
            answers.use_file(str(file_id), by=by)
            return self._file_answer_data(answers, str(file_id))

        return await self._change_answers(request, act, "file answer restored by administrator")

    async def keep_answer(self, request: Request, answer_id: str) -> Any:
        """Say an unused answer stays: the 90 days start again."""

        def act(answers: ApprovedAnswers, by: str) -> dict[str, Any]:
            answers.keep(str(answer_id), by=by)
            return {"kept": str(answer_id)}

        return await self._change_answers(request, act, "kept by administrator")

    async def answer_versions(self, request: Request) -> Any:
        """Every saved version of the approved answers: who, when, the note and what changed."""
        try:
            await self._administrator(request)
            answers = self._answers()
            found = await run_in_threadpool(answers.history)
            return {
                "versions": [
                    {
                        "version": v.number,
                        "author": v.author,
                        "at": v.created_at.isoformat(),
                        "note": v.note,
                        "source": v.source,
                        "changed": list(v.changed),
                        "answers": len(v.answers),
                    }
                    for v in found
                ]
            }
        except _Refused as refused:
            return self._refuse(refused)

    async def answer_version(self, request: Request, version: int) -> Any:
        """One version with its answers."""
        try:
            await self._administrator(request)
            found = await run_in_threadpool(self._answers().version, int(version))
            if found is None:
                raise _Refused(404, "There is no such version", "no such version")
            return {
                "version": found.number,
                "author": found.author,
                "at": found.created_at.isoformat(),
                "note": found.note,
                "source": found.source,
                "changed": list(found.changed),
                "answers": [
                    {
                        "id": a.id,
                        "title": a.title,
                        "keywords": list(a.keywords),
                        "answer": a.text,
                        "expires_on": a.expires.isoformat() if a.expires else None,
                        "by": a.by,
                    }
                    for a in found.answers
                ],
            }
        except _Refused as refused:
            return self._refuse(refused)

    async def answers_export(self, request: Request, version: int) -> Any:
        """One version of the approved answers as Markdown, the hand-written answers' format."""
        try:
            await self._administrator(request)
            text = await run_in_threadpool(self._answers().export, int(version))
            if text is None:
                raise _Refused(404, "There is no such version", "no such version")
            return Response(
                text,
                media_type="text/markdown",
                headers={
                    **SECURITY_HEADERS,
                    "Content-Disposition": f'attachment; filename="approved-answers-v{version}.md"',
                },
            )
        except _Refused as refused:
            return self._refuse(refused)

    async def restore_answers(self, request: Request, version: int) -> Any:
        """Save an earlier version of the approved answers again as a new version."""

        def act(answers: ApprovedAnswers, by: str) -> dict[str, Any]:
            saved = answers.restore(int(version), by=by)
            return {"version": saved.number, "restored": int(version)}

        return await self._change_answers(request, act, "restored by administrator")

    async def assistant_identity(self, request: Request) -> Any:
        """The assistant's name and icon, and the changes waiting for review."""
        try:
            await self._administrator(request)
            return await run_in_threadpool(identity_view, self._config, self._identity_requests)
        except _Refused as refused:
            return self._refuse(refused)

    def _tell_operator_of_identity(self, recorded: Mapping[str, Any]) -> None:
        if self._operator_alerts is None:
            return
        try:
            self._operator_alerts.identity_change_requested(str(recorded["id"]))
        except Exception as exc:
            logger.warning("identity request alert failed: %s", type(exc).__name__)

    async def request_identity_change(self, request: Request, body: Any) -> Any:
        """Record a new name or icon for the operator to apply as a reviewed change."""
        try:
            self._origin(request)
            session = await self._administrator(request)
            if self._identity_requests is None:
                raise _Refused(503, "this service keeps no list of requested changes", "no queue")
            try:
                recorded = await run_in_threadpool(
                    self._identity_requests.add,
                    body.name,
                    body.icon,
                    by=session.reviewer,
                    now=self._now(),
                )
            except SourceRequestError as exc:
                raise _Refused(exc.status, exc.error, "identity request refused") from None
            await run_in_threadpool(self._tell_operator_of_identity, recorded)
            return recorded
        except _Refused as refused:
            return self._refuse(refused)

    async def create_tab_session(self, request: Request, body: Any) -> Any:
        """Exchange the agent's Chatwoot token, checked with Chatwoot, for a session."""
        try:
            self._origin(request)
            client = request.client.host if request.client else "unknown"
            if not self._limiter.allow(client):
                raise _Refused(429, "too many attempts, wait a minute", "rate limited")
            token = str(body.chatwoot_token)
            return await run_in_threadpool(self._exchange, token)
        except _Refused as refused:
            return self._refuse(refused)

    def _exchange(self, token: str) -> Any:
        account = self._settings.account_id
        try:
            profile = self._api.profile(token)
            if account not in profile.roles:
                raise _Refused(403, "not a member of this account", "not in account")
            facts = self._api.inboxes(token)
            inboxes = frozenset(inbox.id for inbox in facts)
        except ChatwootError as exc:
            if exc.status in (401, 403):
                raise _Refused(401, "Chatwoot did not accept that token", "token refused") from None
            raise _Refused(502, "Chatwoot is unavailable", "chatwoot unavailable") from None
        session_token, claims = self._signer.mint_session(
            agent_id=profile.id,
            account_id=account,
            inbox_ids=inboxes,
            ttl=self._settings.session_seconds,
            administrator=profile.roles.get(account) == ADMIN_ROLE,
            inbox_info=[(i.id, i.channel_type, i.name) for i in facts],
        )
        logger.info("draft tab sign-in: agent %s", profile.id)
        return {
            "session_token": session_token,
            "agent_id": profile.id,
            "agent_name": profile.name,
            "administrator": claims.administrator,
            "expires_at": datetime.fromtimestamp(claims.expires_at, tz=UTC).isoformat(),
        }

    async def list_drafts(self, request: Request, conversation_id: int) -> Any:
        """Held drafts in a conversation this agent may see."""
        try:
            session = self._session(request)
            return await run_in_threadpool(self._list, session, int(conversation_id))
        except _Refused as refused:
            return self._refuse(refused)

    def _mode_of(self, conversation: ConversationFacts) -> ModeChoice:
        """The mode the conversation's inbox is delivered under, and where it was set."""
        return self._pipeline.drafts.mode_for(
            channel_kind(conversation.channel), str(conversation.inbox_id)
        )

    def _list(self, session: SessionClaims, conversation_id: int) -> Any:
        conversation = self._may_see(session, conversation_id)
        found = self._store.find_conversation(CHANNEL, str(conversation_id))
        drafts = self._pipeline.drafts.pending(found.id) if found is not None else ()
        mode = self._mode_of(conversation)
        return {
            "conversation_id": conversation_id,
            "mode": mode.mode.value,
            "mode_from": mode.origin(),
            "can_draft": conversation.status == "open" and mode.mode is not DeliveryMode.OFF,
            "drafts": [
                {
                    "id": d.id,
                    "kind": d.kind,
                    "language": d.language,
                    "text": d.text,
                    "sources": [{"id": s, "title": self._titles.get(s, "")} for s in d.sources],
                    "held_because": d.held_because,
                    "created_at": d.created_at.replace(tzinfo=UTC).isoformat(),
                    "category": d.category,
                    "tier": d.tier,
                    "confidence": d.confidence,
                    "classifier": d.classifier,
                    "action_token": self._signer.mint_action(
                        session, conversation_id=conversation_id, draft_id=d.id
                    ),
                }
                for d in drafts
            ],
        }

    def _draft_request_allowed(self) -> bool:
        """At most :data:`MAX_DRAFT_REQUESTS_PER_MINUTE` presses a minute: each calls the model."""
        now = self._clock()
        with self._lock:
            while self._draft_requests and self._draft_requests[0] <= now - 60:
                self._draft_requests.popleft()
            if len(self._draft_requests) >= MAX_DRAFT_REQUESTS_PER_MINUTE:
                return False
            self._draft_requests.append(now)
            return True

    async def draft_reply(self, request: Request, conversation_id: int) -> Any:
        """Write a held draft for the visitor's latest message, because a signed-in agent asked."""
        try:
            self._origin(request)
            session = self._session(request)
            return await run_in_threadpool(self._draft_reply, session, int(conversation_id))
        except _Refused as refused:
            return self._refuse(refused)

    def _draft_reply(self, session: SessionClaims, conversation_id: int) -> Any:
        conversation = self._may_see(session, conversation_id)
        if conversation.status != "open":
            raise _Refused(
                409,
                "Draft a reply is for an open conversation a person is handling",
                "draft request not open",
            )
        kind = channel_kind(conversation.channel)
        inbox = str(conversation.inbox_id)
        if self._pipeline.mode_for(kind, inbox).mode is DeliveryMode.OFF:
            raise _Refused(409, "Delivery is off for this inbox", "draft request delivery off")
        found = self._store.find_conversation(CHANNEL, str(conversation_id))
        if found is None:
            raise _Refused(
                409, "inbox-core has not seen this conversation yet", "draft request unknown"
            )
        if not self._draft_request_allowed():
            raise _Refused(429, "Too many drafts this minute; wait a little", "draft rate")
        try:
            result = self._pipeline.draft_on_demand(found.id, channel_kind=kind, inbox=inbox)
        except DraftRefusedError as refused:
            raise _Refused(409, str(refused), "draft request refused") from None
        logger.info(
            "draft requested: agent %s, conversation %s: %s",
            session.agent_id,
            conversation_id,
            result.outcome,
        )
        if result.outcome == "drafted":
            self._note(
                conversation_id,
                f"inbox-core draft {result.draft_id} written on request of agent "
                f"{session.agent_id}.",
            )
        return {
            "outcome": result.outcome,
            "reason": result.reason,
            "code": result.code,
            "draft_id": result.draft_id,
            "replaced": result.replaced,
        }

    def _authorise_action(
        self, request: Request, conversation_id: int, draft_id: int, action_token: str
    ) -> SessionClaims:
        self._origin(request)
        session = self._session(request)
        try:
            self._signer.verify_action(
                action_token, session, conversation_id=conversation_id, draft_id=draft_id
            )
        except TabAuthError as exc:
            status = 401 if exc.reason in ("expired token", "malformed token") else 403
            raise _Refused(status, "this action is not allowed", exc.reason) from None
        return session

    async def send_draft(
        self, request: Request, conversation_id: int, draft_id: int, body: Any
    ) -> Any:
        """Send a draft as the signed-in agent's decision."""
        try:
            session = self._authorise_action(
                request, int(conversation_id), int(draft_id), str(body.action_token)
            )
            return await run_in_threadpool(
                self._send, session, int(conversation_id), int(draft_id), str(body.text)
            )
        except _Refused as refused:
            return self._refuse(refused)

    def _send(self, session: SessionClaims, conversation_id: int, draft_id: int, text: str) -> Any:
        conversation = self._may_see(session, conversation_id)
        held = self._draft_in(conversation_id, draft_id)
        self._reply_window_open(conversation)
        try:
            result = self._pipeline.drafts.send(
                draft_id,
                reviewer=session.reviewer,
                text=text,
                channel_kind=channel_kind(conversation.channel),
                inbox=str(conversation.inbox_id),
            )
        except DraftNotPendingError:
            raise _Refused(409, "this draft was already dealt with", "draft not pending") from None
        except ReleaseRefusedError:
            raise _Refused(409, "delivery is off", "delivery off") from None
        except DraftSendFailedError:
            raise _Refused(502, "Chatwoot refused the message", "send failed") from None
        except ValueError:
            raise _Refused(400, "a reply cannot be empty", "empty text") from None
        how = "edited" if result.outcome == "sent_edited" else "as written"
        if self._approved is not None:
            try:
                self._approved.record_citations(held.sources)
            except Exception as exc:
                logger.warning("draft %s: answer use not kept (%s)", draft_id, type(exc).__name__)
        if result.outcome == "sent_edited" and self._suggestions is not None:
            try:
                count_edited_send(
                    self._suggestions,
                    self._store,
                    draft_id=draft_id,
                    original=held.text,
                    at=self._now(),
                )
            except Exception as exc:
                logger.warning("draft %s: edit not counted (%s)", draft_id, type(exc).__name__)
        self._after_review(
            conversation_id, f"inbox-core draft {draft_id} sent {how} by agent {session.agent_id}."
        )
        return {"draft_id": draft_id, "outcome": result.outcome, "reviewer": result.reviewer}

    async def discard_draft(
        self, request: Request, conversation_id: int, draft_id: int, body: Any
    ) -> Any:
        """Discard a draft."""
        try:
            session = self._authorise_action(
                request, int(conversation_id), int(draft_id), str(body.action_token)
            )
            return await run_in_threadpool(
                self._discard, session, int(conversation_id), int(draft_id)
            )
        except _Refused as refused:
            return self._refuse(refused)

    def _discard(self, session: SessionClaims, conversation_id: int, draft_id: int) -> Any:
        self._may_see(session, conversation_id)
        self._draft_in(conversation_id, draft_id)
        try:
            result = self._pipeline.drafts.discard(draft_id, reviewer=session.reviewer)
        except DraftNotPendingError:
            raise _Refused(409, "this draft was already dealt with", "draft not pending") from None
        self._after_review(
            conversation_id, f"inbox-core draft {draft_id} discarded by agent {session.agent_id}."
        )
        return {"draft_id": draft_id, "outcome": result.outcome, "reviewer": result.reviewer}

    def _after_review(self, conversation_id: int, text: str) -> None:
        """A staff note saying who did what, and the pending label off once nothing waits."""
        self._note(conversation_id, text)
        found = self._store.find_conversation(CHANNEL, str(conversation_id))
        if found is not None and not self._store.held_for_review(found.id):
            try:
                self._api.remove_labels(conversation_id, (REVIEW_LABEL,))
            except ChatwootError as exc:
                logger.warning("could not clear the review label: %s", exc.status)

    def _note(self, conversation_id: int, text: str) -> None:
        try:
            self._api.add_private_note(conversation_id, text)
        except ChatwootError as exc:
            logger.warning("review note failed: %s", exc.status)


def _machine_mail(record: AuditRecord) -> bool:
    """Whether the message needs nobody: machine mail by its headers, or triaged ``automated``."""
    if record.decision == "dropped":
        return record.guard in MACHINE_MAIL_GUARDS
    return record.decision == "skipped" and record.category == AUTOMATED_CATEGORY


def create_app(service: ChatwootService) -> FastAPI:
    """The FastAPI app: the generated router over ``service``, docs pages off."""
    app = FastAPI(
        title="inbox-core Chatwoot connection", docs_url=None, redoc_url=None, openapi_url=None
    )
    app.include_router(build_router(service))

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        # FastAPI's default 422 echoes the input back, which could be a draft's
        # text or a token. Answer with a fixed phrase instead. A malformed
        # webhook is an unverified one.
        if request.url.path.startswith("/chatwoot/webhook/"):
            service._count("rejected", "malformed")
            return _problem(401, "not verified")
        return _problem(422, "invalid request")

    return app
