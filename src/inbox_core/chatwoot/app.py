"""Building the Chatwoot service from its settings.

:func:`build_service` assembles the parts: the SQL store (encryption is
required, because the store is the draft review queue), the Chatwoot API with
the bot's token, the sink and hand-off actions, the classifier, the handlers
and the pipeline. Everything is a parameter, so a deployment with its own
classifier or handlers calls it with them.

Classifiers by ``INBOX_CORE_CLASSIFIER``:

- ``litellm`` (default): :class:`inbox_core.adapters.litellm.LiteLLMClassifier`,
  with a LiteLLM generator for grounded answers. Needs ``inbox-core[litellm]``
  and a provider key in the environment. ``INBOX_CORE_MODEL`` names the model
  (Gemini Flash-Lite by default); ``INBOX_CORE_MODEL_API_BASE`` and
  ``INBOX_CORE_MODEL_API_KEY`` point both at a LiteLLM gateway instead of the
  provider, for example ``litellm_proxy/<model group>`` behind
  ``http://litellm:4000`` with the gateway's key. ``INBOX_CORE_MODEL_TIMEOUT``
  is how many seconds each model call may take (10 for the classifier and 15
  for the answer unless set): a gateway that falls back from one route to the
  next needs room for every route's own timeout.
- ``example-keywords``: the worked example's deterministic keyword stand-in
  and an extractive generator. Not a model and not accurate; for local runs
  and the end-to-end suite, which need no network beyond Chatwoot.

``INBOX_CORE_MODE`` replaces the client's delivery mode for every channel
(anything unknown reads as ``off``). ``INBOX_CORE_MODE_CHANNELS`` sets it for
a kind of channel and ``INBOX_CORE_MODE_INBOXES`` for one Chatwoot inbox, as
``key=mode`` entries separated by commas (``web_widget=auto,email=draft``;
``12=draft``). Together they are the runtime layer of delivery modes, which
comes before everything the client's ``[delivery]`` says
(:class:`inbox_core.delivery.DeliveryModes`); an entry that cannot be read,
or that names no channel kind or inbox id, stops the service from starting
(:func:`mode_overrides`).

``INBOX_CORE_ALERT_URL``, an Apprise URL such as a Discord webhook, is the
operator's: hand-offs and held drafts are notified there as well as to the
client's own ``[notifications]``, and so is a model that stops answering, at
most once a day (:mod:`inbox_core.alerts`). Alerts are best effort: a URL
Apprise refuses is logged and alerts are off (:func:`operator_alert_env`); the
service still starts.
"""

from __future__ import annotations

import logging
import math
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
from sqlalchemy import create_engine

from inbox_core.alerts import ALERT_URL_SETTING, OperatorAlerts, with_operator_alerts
from inbox_core.channels.email import AutomatedSenderGuard, AutoSubmittedGuard
from inbox_core.chatwoot.api import ChatwootApi
from inbox_core.chatwoot.console import (
    AuditReader,
    IdentityRequests,
    SourceRequests,
    jsonl_audit_reader,
    memory_audit_reader,
)
from inbox_core.chatwoot.history import ChatwootHistory
from inbox_core.chatwoot.model_console import (
    CreditReader,
    ModelConsole,
    ParameterStore,
    SsmParameterStore,
    openrouter_credit,
)
from inbox_core.chatwoot.service import ChatwootService, Submit, thread_submit
from inbox_core.chatwoot.settings import ChatwootSettings, SettingsError
from inbox_core.chatwoot.sink import ChatwootHandOff, ChatwootReplySink
from inbox_core.config import ClientConfig, ConfigError, load_config
from inbox_core.crypto import parse_keys
from inbox_core.delivery import (
    Delivery,
    DeliveryMode,
    DeliveryModes,
    InMemorySendCaps,
    ModeSettings,
    parse_mode,
    parse_mode_list,
)
from inbox_core.guards import default_guards
from inbox_core.handlers import (
    ExtractiveGenerator,
    Generator,
    GroundedAnswer,
    Handler,
    HandlerRegistry,
    Template,
)
from inbox_core.knowledge import InMemoryRetriever, KnowledgeEntry, load_markdown_knowledge
from inbox_core.notify import LinkBuilder, Notifications, build_notifications
from inbox_core.pipeline import (
    AuditSink,
    Escalation,
    InMemoryAuditSink,
    JsonlAuditSink,
    LoggingAuditSink,
    Pipeline,
)
from inbox_core.store.sqlalchemy import SqlAlchemyConversationStore, create_schema
from inbox_core.triage import TriageClassifier

__all__ = [
    "DEFAULT_MIN_SCORE",
    "LoggingNotifier",
    "ServiceParts",
    "build_service",
    "chatwoot_link",
    "chatwoot_notifications",
    "default_handlers",
    "delivery_modes",
    "mode_overrides",
    "operator_alert_env",
    "operator_alerts",
]

logger = logging.getLogger("inbox_core.chatwoot")


class LoggingNotifier:
    """Logs each hand-off by ids. In Chatwoot, opening the conversation is what tells a person."""

    def notify(self, escalation: Escalation) -> None:
        """Log ``escalation``'s ids, category, tier and reason."""
        logger.info(
            "hand-off conversation %s message %s: %s %s (%s)",
            escalation.thread_key,
            escalation.message_id,
            escalation.category,
            escalation.tier,
            escalation.reason,
        )


MODE_CHANNELS_SETTING = "INBOX_CORE_MODE_CHANNELS"
MODE_INBOXES_SETTING = "INBOX_CORE_MODE_INBOXES"


def mode_overrides(env: Mapping[str, str]) -> ModeSettings:
    """The runtime layer of delivery modes, from ``INBOX_CORE_MODE`` and its two lists.

    ``INBOX_CORE_MODE`` keeps its fail-closed reading (:func:`parse_mode`);
    the lists raise :class:`SettingsError` for anything they cannot use.
    """
    raw = env.get("INBOX_CORE_MODE", "").strip()
    lists: dict[str, dict[str, DeliveryMode]] = {}
    for name, setting in (("channels", MODE_CHANNELS_SETTING), ("inboxes", MODE_INBOXES_SETTING)):
        try:
            lists[name] = parse_mode_list(env.get(setting, ""), setting=setting)
            ModeSettings(**{name: lists[name]})  # type: ignore[arg-type]
        except ValueError as exc:
            message = str(exc)
            raise SettingsError(
                message if message.startswith(setting) else f"{setting}: {message}"
            ) from None
    return ModeSettings(
        mode=parse_mode(raw) if raw else None,
        channels=lists["channels"],
        inboxes=lists["inboxes"],
    )


def delivery_modes(config: ClientConfig, env: Mapping[str, str]) -> DeliveryModes:
    """Every message's delivery mode: the runtime layer from ``env``, then the client's."""
    return DeliveryModes(client=config.delivery.modes, override=mode_overrides(env))


def chatwoot_link(settings: ChatwootSettings) -> LinkBuilder:
    """Links to a conversation in the agent dashboard, where the draft tab is too."""
    base = f"{settings.chatwoot_origin}/app/accounts/{settings.account_id}/conversations"

    def link(channel: str, thread_key: str, conversation_id: int | None) -> str:
        return f"{base}/{thread_key}" if thread_key.isdigit() else ""

    return link


def chatwoot_notifications(
    settings: ChatwootSettings, config: ClientConfig, env: Mapping[str, str]
) -> Notifications | None:
    """The client's notifier, linking to Chatwoot unless ``notifications.link`` is set.

    With ``INBOX_CORE_ALERT_URL`` in ``env`` the operator's URL is notified too
    (:func:`inbox_core.alerts.with_operator_alerts`).
    """
    config = with_operator_alerts(config, env)
    link = None if config.notifications.link else chatwoot_link(settings)
    return build_notifications(config, env=env, link=link)


def operator_alert_env(env: Mapping[str, str]) -> Mapping[str, str]:
    """``env``, without ``INBOX_CORE_ALERT_URL`` if Apprise refuses it, with a warning.

    Operator alerts are best effort: a mistyped URL turns them off, never the service.
    """
    url = env.get(ALERT_URL_SETTING, "").strip()
    if not url:
        return env
    from inbox_core.adapters.apprise import AppriseTransport

    try:
        AppriseTransport([url])
    except ConfigError:
        logger.warning(
            "%s is not a URL Apprise accepts: operator alerts are off", ALERT_URL_SETTING
        )
        return {key: value for key, value in env.items() if key != ALERT_URL_SETTING}
    return env


def operator_alerts(
    config: ClientConfig, env: Mapping[str, str], store: SqlAlchemyConversationStore
) -> OperatorAlerts | None:
    """Alerts to ``INBOX_CORE_ALERT_URL`` about the service itself, or None without one."""
    url = env.get(ALERT_URL_SETTING, "").strip()
    if not url:
        return None
    from inbox_core.adapters.apprise import AppriseTransport

    return OperatorAlerts(
        AppriseTransport([url]),
        organisation=config.organisation.name,
        claim=store.claim_reminder,
        release=store.release_reminder,
    )


def console_audit_reader(audit: AuditSink) -> AuditReader | None:
    """How the console reads back ``audit``, or None for a sink that cannot be read."""
    if isinstance(audit, JsonlAuditSink):
        return jsonl_audit_reader(audit.path)
    if isinstance(audit, InMemoryAuditSink):
        records = audit.records
        return memory_audit_reader(lambda: records)
    return None


@dataclass(frozen=True)
class ServiceParts:
    """What :func:`build_service` built, for tests and for operators' own wiring."""

    service: ChatwootService
    pipeline: Pipeline
    store: SqlAlchemyConversationStore
    api: ChatwootApi


DEFAULT_MIN_SCORE = 2.0
"""The service's minimum retrieval score when neither the operator nor the client sets one."""


MAX_MODEL_TIMEOUT = 300.0
"""The longest ``INBOX_CORE_MODEL_TIMEOUT`` accepted, in seconds."""


def model_timeout(raw: str) -> float | None:
    """``INBOX_CORE_MODEL_TIMEOUT`` in seconds, or ``None`` when it is not set.

    Raises :class:`SettingsError` for anything but a number above zero and at
    most :data:`MAX_MODEL_TIMEOUT`, so a typo fails at start rather than turning
    every model call into an instant hand-off or an endless wait.
    """
    text = raw.strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        seconds = math.nan
    if not 0 < seconds <= MAX_MODEL_TIMEOUT:
        raise SettingsError(
            f"INBOX_CORE_MODEL_TIMEOUT must be a number of seconds above 0 "
            f"and at most {MAX_MODEL_TIMEOUT:g}"
        )
    return seconds


def default_handlers(
    config: ClientConfig,
    retriever: InMemoryRetriever,
    generator: Generator,
    *,
    min_score: float | None = None,
) -> HandlerRegistry:
    """A template for each auto-answered category that has one, else a grounded answer.

    A grounded answer uses passages scoring at least ``min_score``, else the
    client's ``knowledge.min_score``, else :data:`DEFAULT_MIN_SCORE`. A client
    with ``knowledge.answering = "whole"`` is answered from every one of the
    retriever's entries instead (:meth:`GroundedAnswer.whole_knowledge`), which
    raises :class:`inbox_core.config.ConfigError` for knowledge over its
    ``knowledge.whole_max_tokens``, so the service does not start.

    The extractive stand-in answers from the best passage alone, so it is given
    only that one: the sources kept for staff must be the ones it was written from.
    Replies do not name their sources; the audit record, the draft tab and a
    private note on the conversation do.
    """
    limit = 1 if isinstance(generator, ExtractiveGenerator) else 3
    if min_score is None:
        min_score = config.knowledge.min_score
    if min_score is None:
        min_score = DEFAULT_MIN_SCORE
    handlers: dict[str, Handler] = {}
    for name in sorted(config.triage.auto_answer_categories):
        if name in config.templates:
            handlers[name] = Template.from_config(config, name)
        elif config.knowledge.answering == "whole":
            handlers[name] = GroundedAnswer.whole_knowledge(config, retriever.entries, generator)
        else:
            handlers[name] = GroundedAnswer(retriever, generator, min_score=min_score, limit=limit)
    return HandlerRegistry(handlers)


def model_console_from_env(
    env: Mapping[str, str],
    store: ParameterStore | None = None,
    credit: CreditReader | None = None,
) -> ModelConsole:
    """The Model and cost view's sources; changes need a secret store.

    ``INBOX_CORE_MODEL_STORE_PREFIX`` (Parameter Store's path, such as
    ``/inbox-core/demo``) turns the store on, signing in with the instance's
    role in ``AWS_REGION``; ``INBOX_CORE_SPEND_SNAPSHOT`` is the file the spend
    watch writes. With neither, the view shows what it has and changes nothing.
    """
    prefix = env.get("INBOX_CORE_MODEL_STORE_PREFIX", "").strip()
    if store is None and prefix:
        region = env.get("AWS_REGION", "").strip()
        if not region:
            raise ConfigError("INBOX_CORE_MODEL_STORE_PREFIX needs AWS_REGION")
        store = SsmParameterStore.from_env(prefix, region)
    snapshot = env.get("INBOX_CORE_SPEND_SNAPSHOT", "").strip()
    return ModelConsole(store, Path(snapshot) if snapshot else None, credit=openrouter_credit)


def build_service(
    settings: ChatwootSettings,
    *,
    env: Mapping[str, str] | None = None,
    config: ClientConfig | None = None,
    classifier: TriageClassifier | None = None,
    handlers: HandlerRegistry | None = None,
    audit: AuditSink | None = None,
    transport: httpx.BaseTransport | None = None,
    submit: Submit | None = None,
    sleep: Callable[[float], object] | None = None,
    clock: Callable[[], float] | None = None,
    parameter_store: ParameterStore | None = None,
    credit_reader: CreditReader | None = None,
) -> ServiceParts:
    """Every part of the service, from settings and the ``INBOX_CORE_*`` environment."""
    source = operator_alert_env(os.environ if env is None else env)
    seconds = clock or time.time

    def now() -> datetime:
        # One clock for the service, the store and the pipeline.
        return datetime.fromtimestamp(seconds(), tz=UTC)

    cipher = parse_keys(settings.encryption_keys, setting="INBOX_CORE_ENCRYPTION_KEYS")
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    create_schema(engine)
    store = SqlAlchemyConversationStore(engine, cipher=cipher, clock=now)
    try:
        api = ChatwootApi(
            settings.chatwoot_url, settings.account_id, settings.bot_token, transport=transport
        )

        entries: tuple[KnowledgeEntry, ...] = ()
        retriever = InMemoryRetriever(())
        if config is None or handlers is None:
            from inbox_core.examples.demo import EXAMPLE_DIR, example_retriever

            config_path = source.get("INBOX_CORE_CONFIG", "").strip()
            knowledge_path = source.get("INBOX_CORE_KNOWLEDGE", "").strip()
            config = config or load_config(Path(config_path or EXAMPLE_DIR / "client.toml"))
            if knowledge_path:
                entries = load_markdown_knowledge(Path(knowledge_path))
                retriever = InMemoryRetriever(entries)
            else:
                retriever = example_retriever()
                entries = load_markdown_knowledge(EXAMPLE_DIR / "knowledge.md")
        kind = source.get("INBOX_CORE_CLASSIFIER", "litellm").strip()
        generator: Generator
        if kind == "example-keywords":
            from inbox_core.examples.demo import KeywordClassifier

            classifier = classifier or KeywordClassifier()
            generator = ExtractiveGenerator()
        elif kind == "litellm":
            from inbox_core.adapters.litellm import (
                CLASSIFIER_TIMEOUT,
                DEFAULT_MODEL,
                GENERATOR_TIMEOUT,
                LiteLLMClassifier,
                LiteLLMGenerator,
                client_id,
            )

            model = source.get("INBOX_CORE_MODEL", "").strip() or DEFAULT_MODEL
            api_base = source.get("INBOX_CORE_MODEL_API_BASE", "").strip() or None
            api_key = source.get("INBOX_CORE_MODEL_API_KEY", "").strip() or None
            # Unset keeps each call's own default wait.
            timeout = model_timeout(source.get("INBOX_CORE_MODEL_TIMEOUT", ""))
            classifier = classifier or LiteLLMClassifier(
                config,
                model=model,
                api_base=api_base,
                api_key=api_key,
                timeout=timeout or CLASSIFIER_TIMEOUT,
            )
            generator = LiteLLMGenerator(
                model=model,
                api_base=api_base,
                api_key=api_key,
                timeout=timeout or GENERATOR_TIMEOUT,
                client_id=client_id(config),
            )
        else:
            raise SettingsError("INBOX_CORE_CLASSIFIER must be litellm or example-keywords")
        handlers = handlers or default_handlers(config, retriever, generator)
        history: ChatwootHistory | None = None
        if config.history.enabled:
            if not settings.history_token:
                raise SettingsError(
                    "CHATWOOT_HISTORY_TOKEN is not set, which history.turns needs: an agent's "
                    "token, because a bot's may not list messages"
                )
            history = ChatwootHistory(
                ChatwootApi(
                    settings.chatwoot_url,
                    settings.account_id,
                    settings.history_token,
                    transport=transport,
                )
            )
        overrides = mode_overrides(source)
        audit_path = source.get("INBOX_CORE_AUDIT_PATH", "").strip()
        status_path = source.get("INBOX_CORE_KNOWLEDGE_STATUS", "").strip()
        requests_path = source.get("INBOX_CORE_SOURCE_REQUESTS", "").strip()
        identity_path = source.get("INBOX_CORE_IDENTITY_REQUESTS", "").strip()
        model_console = model_console_from_env(source, parameter_store, credit_reader)
        audit = audit or (JsonlAuditSink(audit_path) if audit_path else LoggingAuditSink())

        sink = ChatwootReplySink(api, sleep=sleep or time.sleep)
        handoff = ChatwootHandOff(api, assignee_id=settings.assignee_id)
        notifications = chatwoot_notifications(settings, config, source)
        alerts = operator_alerts(config, source, store)
        pipeline = Pipeline(
            config=config,
            classifier=classifier,
            handlers=handlers,
            sink=sink,
            store=store,
            notifier=LoggingNotifier(),
            audit=audit,
            handoff_actions=handoff,
            notifications=notifications,
            alerts=alerts,
            history=history,
            mode_override=overrides,
            # Machine mail (an out-of-office reply, a notification from a
            # no-reply address, bulk mail) is dropped before any other guard:
            # it needs neither an answer nor a person, whatever its size.
            guards=(AutoSubmittedGuard(), AutomatedSenderGuard(), *default_guards()),
            # Every reply staff make reaches the service: in Chatwoot, and from
            # Meta's apps as echoes (inbox_core.chatwoot.webhook).
            sees_person_replies=True,
            clock=now,
        )
        modes = pipeline.modes
        fallback = Delivery(
            sink,
            # The service gives each fallback its conversation's own mode.
            mode=modes.resolve().mode,
            auto_languages=config.delivery.auto_languages,
            caps=InMemorySendCaps.from_policy(config.delivery),
        )
        service = ChatwootService(
            settings=settings,
            config=config,
            pipeline=pipeline,
            store=store,
            api=api,
            handoff=handoff,
            fallback_delivery=fallback,
            source_titles={entry.id: entry.title for entry in entries},
            audit_reader=console_audit_reader(audit),
            operator_alerts=alerts,
            knowledge_status=Path(status_path) if status_path else None,
            source_requests=(
                SourceRequests(Path(requests_path), configured=config.knowledge.sources)
                if requests_path
                else None
            ),
            identity_requests=(
                IdentityRequests(Path(identity_path), config=config) if identity_path else None
            ),
            model_console=model_console,
            submit=submit or thread_submit,
            sleep=sleep or time.sleep,
            clock=seconds,
        )
        every = (*modes.override.every_mode(), *modes.client.every_mode())
        if all(mode is DeliveryMode.OFF for mode in every):
            logger.warning("delivery mode is off: nothing will be sent or drafted")
        elif modes.strictest() is DeliveryMode.OFF:
            logger.warning("delivery mode is off for some channels or inboxes")
    except BaseException:
        # Nothing else holds the engine yet; do not leak its connections.
        engine.dispose()
        raise
    return ServiceParts(service, pipeline, store, api)
