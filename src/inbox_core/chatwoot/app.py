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
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import create_engine

from inbox_core.alerts import ALERT_URL_SETTING, OperatorAlerts, with_operator_alerts
from inbox_core.approved_answers import SqlAlchemyApprovedAnswers
from inbox_core.approved_service import ApprovedAnswers
from inbox_core.channels.email import AutomatedSenderGuard, AutoSubmittedGuard
from inbox_core.chatwoot.api import ChatwootApi
from inbox_core.chatwoot.console import (
    AuditReader,
    IdentityRequests,
    SourceRequests,
    jsonl_audit_reader,
    memory_audit_reader,
)
from inbox_core.chatwoot.gaps import ChatwootEvidence
from inbox_core.chatwoot.history import ChatwootHistory
from inbox_core.chatwoot.host_steps import (
    HISTORY_TOKEN,
    BrokerHostSteps,
    BrokerUnreachableError,
    HostSteps,
    RouteLabels,
    SecretLayer,
    Step,
    StepFailed,
)
from inbox_core.chatwoot.live import Assembled, LiveSettings, file_digest
from inbox_core.chatwoot.model_console import (
    BrokerParameterStore,
    ModelConsole,
    ParameterStore,
)
from inbox_core.chatwoot.service import ChatwootService, Submit, thread_submit
from inbox_core.chatwoot.settings import ChatwootSettings, SettingsError
from inbox_core.chatwoot.sink import ChatwootHandOff, ChatwootReplySink
from inbox_core.config import ClientConfig, ConfigError, load_config, read_config_mapping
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
from inbox_core.evals.golden import read_golden_cases
from inbox_core.evals.judge import Judge
from inbox_core.golden_runs import GoldenRuns
from inbox_core.guards import default_guards
from inbox_core.handlers import (
    ExtractiveGenerator,
    Generator,
    GroundedAnswer,
    Handler,
    HandlerRegistry,
    Template,
)
from inbox_core.knowledge import (
    DEFAULT_STOPWORDS,
    InMemoryRetriever,
    KnowledgeEntry,
    load_markdown_knowledge,
)
from inbox_core.knowledge.hybrid import Embedder, HybridRetriever
from inbox_core.knowledge.live import (
    KnowledgeView,
    LiveEntries,
    LiveKnowledge,
    LiveTitles,
    split_layers,
)
from inbox_core.notify import LinkBuilder, Notifications, build_notifications
from inbox_core.pipeline import (
    AuditSink,
    Escalation,
    InMemoryAuditSink,
    JsonlAuditSink,
    LoggingAuditSink,
    Pipeline,
)
from inbox_core.quick_replies import QuickReplies
from inbox_core.settings_checks import known_question_problems
from inbox_core.settings_versions import (
    SettingsRejected,
    SqlAlchemySettingsVersions,
    normalise_golden,
)
from inbox_core.store.sqlalchemy import SqlAlchemyConversationStore, create_schema
from inbox_core.suggestions import (
    Suggester,
    SuggestionAdmin,
    SuggestionStore,
    SuggestionWriter,
    TrialAnswer,
)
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
    "golden_file_cases",
    "golden_path",
    "judge_for",
    "mode_overrides",
    "operator_alert_env",
    "operator_alerts",
    "running_config",
    "settings_candidates",
    "settings_to_run",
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
    suggestion_writer: SuggestionWriter | None = None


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
    retriever: InMemoryRetriever | LiveKnowledge | KnowledgeView,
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
    ``knowledge.whole_max_tokens``, so the service does not start. Given a
    :class:`inbox_core.knowledge.live.LiveKnowledge`, an answer follows the approved answers as
    they change, and each message is answered from the knowledge as it was when it began.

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
            handlers[name] = GroundedAnswer.whole_knowledge(
                config,
                retriever.entries,
                generator,
                live=retriever.whole() if isinstance(retriever, LiveKnowledge) else None,
            )
        elif isinstance(retriever, LiveKnowledge | KnowledgeView) and retriever.vectors is not None:
            handlers[name] = GroundedAnswer(
                HybridRetriever(retriever, floor=min_score),
                generator,
                min_score=min_score,
                limit=limit,
            )
        else:
            handlers[name] = GroundedAnswer(retriever, generator, min_score=min_score, limit=limit)
    return HandlerRegistry(handlers)


def source_requests_for(path: str, config: ClientConfig) -> SourceRequests | None:
    """The list of requested knowledge sources, checked against ``config``'s own sources."""
    return SourceRequests(Path(path), configured=config.knowledge.sources) if path else None


def identity_requests_for(path: str, config: ClientConfig) -> IdentityRequests | None:
    """The list of requested name and icon changes, checked against ``config``."""
    return IdentityRequests(Path(path), config=config) if path else None


GOLDEN_SETTING = "INBOX_CORE_GOLDEN"


def golden_path(env: Mapping[str, str]) -> Path | None:
    """The client's golden set file, from ``INBOX_CORE_GOLDEN``, or None when it has none."""
    raw = env.get(GOLDEN_SETTING, "").strip()
    return Path(raw) if raw else None


def golden_file_cases(env: Mapping[str, str]) -> tuple[list[dict[str, Any]] | None, str]:
    """The golden set file's cases to import with the client file, and their digest.

    ``(None, "")`` when ``INBOX_CORE_GOLDEN`` names no file, or names one that
    cannot be read or cannot be kept with a version: a bad file is logged and
    the versions keep the cases they have, which a draft that lets the
    assistant answer more is still tested against before it is published.
    """
    path = golden_path(env)
    if path is None:
        return None, ""
    try:
        raw = read_golden_cases(path)
        cases = normalise_golden(raw)
    except SettingsRejected as exc:
        logger.warning("the golden set file was not imported (%d problems)", len(exc.problems))
        return None, ""
    except Exception as exc:
        # Only the type: a parser's message can quote the file's text.
        logger.warning("the golden set file was not imported (%s)", type(exc).__name__)
        return None, ""
    return cases, file_digest({"cases": cases})


def judge_for(
    config: ClientConfig, env: Mapping[str, str], kind: str, model: str, api_base: str
) -> Judge | None:
    """The groundedness judge for the golden set's dry run, or None without a real model.

    It calls the model the way the service does, with its key and gateway. Behind
    a gateway, which serves only the client's own model group, the judge is that
    model unless ``INBOX_CORE_JUDGE_MODEL`` names another.
    """
    if kind != "litellm":
        return None
    from inbox_core.evals.cli import DEFAULT_JUDGE_MODEL
    from inbox_core.evals.judge import JUDGE_TIMEOUT, LiteLLMJudge

    named = env.get("INBOX_CORE_JUDGE_MODEL", "").strip()
    chosen = named or (model if api_base else DEFAULT_JUDGE_MODEL)
    key = env.get("INBOX_CORE_MODEL_API_KEY", "").strip() or None
    # Unset keeps the judge's own limit; a judge call never waits for ever.
    timeout = model_timeout(env.get("INBOX_CORE_MODEL_TIMEOUT", ""))
    return LiteLLMJudge(
        config,
        model=chosen,
        api_base=api_base or None,
        api_key=key,
        timeout=timeout or JUDGE_TIMEOUT,
    )


def model_console_from_env(
    env: Mapping[str, str],
    store: ParameterStore | None = None,
) -> ModelConsole:
    """The Models page's sources; changes need a secret store.

    ``INBOX_CORE_MODEL_STORE_SOCKET`` is the Unix socket of the host's settings
    broker (``deploy/aws/files/ssm-settings.py``), which holds the permission to
    write the secret store; ``INBOX_CORE_SPEND_SNAPSHOT`` is the file the spend
    watch writes. With neither, the view shows what it has and changes nothing.
    """
    path = env.get("INBOX_CORE_MODEL_STORE_SOCKET", "").strip()
    if store is None and path:
        store = BrokerParameterStore(path)
    snapshot = env.get("INBOX_CORE_SPEND_SNAPSHOT", "").strip()
    return ModelConsole(store, Path(snapshot) if snapshot else None)


class HistoryTokenMissingError(ConfigError, SettingsError):
    """History is on and no token reads it: a draft's check says so, and a start stops."""


class SuggestionsKeyMissingError(ConfigError, SettingsError):
    """Suggested answers are on and no reader key reads replies: a check says so."""


def host_steps_from_env(env: Mapping[str, str]) -> HostSteps | None:
    """The host's step broker, on the socket ``INBOX_CORE_HOST_STEP_SOCKET`` names, if it names one.

    With none, the console changes no bot attachment and no secret, and says why.
    """
    path = env.get("INBOX_CORE_HOST_STEP_SOCKET", "").strip()
    return BrokerHostSteps(path) if path else None


def follow_file_bot(
    steps: HostSteps | None, before: Mapping[str, Any], after: Mapping[str, Any]
) -> None:
    """Make Chatwoot's bot take the name and icon a newly imported client file changed.

    The account seed leaves the bot alone on a host with a step broker, so without this
    the disclosure would name the assistant one thing and Chatwoot's bot another. A
    failure is logged and the version still runs; the bot keeps its old name until a
    different name is published from Settings.
    """
    if steps is None:
        return
    try:
        old = ClientConfig.from_mapping(before, "the earlier version").agent
        new = ClientConfig.from_mapping(after, "the imported file").agent
        step = Step(
            "bot_profile",
            name=new.name if new.name != old.name else None,
            icon=(new.icon or "") if new.icon != old.icon else None,
        )
        if step.name is not None or step.icon is not None:
            steps.run([step])
    except (StepFailed, ConfigError) as exc:
        why = exc.reason if isinstance(exc, StepFailed) else "the settings do not read"
        logger.warning("the bot was not changed to the imported file's name or icon (%s)", why)


def settings_candidates(
    versions: SqlAlchemySettingsVersions,
    file_config: ClientConfig,
    skipped: list[int] | None = None,
) -> Iterator[tuple[ClientConfig, int]]:
    """The settings to try running, best first, each with its version number (0 for the file).

    The saved versions from the newest down, skipping any that no longer
    validates (a newer release can reject an older version), then the client
    file. A restart therefore keeps the console's newest settings that work
    instead of falling back to the file. A version skipped for not validating
    is added to ``skipped`` when it is given.

    Once a saved version has suggested answers off, an older saved version with
    them on is passed over: falling back to it after the newer one failed to
    build would turn on a setting an administrator had turned off. The client
    file stays the last resort.
    """
    turned_off = False
    for version in versions.history():
        raw = version.mapping.get("suggestions")
        on = isinstance(raw, dict) and raw.get("enabled") is True
        if turned_off and on:
            logger.warning(
                "settings version %d turns suggested answers on, but a newer version turned "
                "them off; skipping it",
                version.number,
            )
            if skipped is not None:
                skipped.append(version.number)
            continue
        turned_off = turned_off or not on
        try:
            yield (
                ClientConfig.from_mapping(version.mapping, f"settings version {version.number}"),
                version.number,
            )
        except ConfigError as exc:
            logger.warning(
                "settings version %d no longer validates (%d problems); skipping it",
                version.number,
                len(exc.problems),
            )
            if skipped is not None:
                skipped.append(version.number)
    yield file_config, 0


def settings_to_run(
    versions: SqlAlchemySettingsVersions, file_config: ClientConfig
) -> tuple[ClientConfig, int]:
    """The first of :func:`settings_candidates`: what ``remind``, ``modes`` and ``questions`` read.

    Those commands build nothing, so they cannot know a version fails to build
    on this host; the service skips such a version and these may differ from it
    until that version is restored or replaced.
    """
    return next(settings_candidates(versions, file_config))


def running_config(path: Path, database_url: str) -> ClientConfig:
    """The settings a command that reads them runs on: ``remind``, ``modes``, ``questions``."""
    file_config = load_config(path)
    if not database_url:
        return file_config
    engine = create_engine(database_url)
    try:
        create_schema(engine)
        return settings_to_run(SqlAlchemySettingsVersions(engine), file_config)[0]
    finally:
        engine.dispose()


def tell_operator_of(version: int, live: int, alerts: OperatorAlerts | None) -> None:
    """Tell the operator, once, that a restart skipped ``version`` and now runs ``live``."""
    if alerts is None:
        return
    try:
        alerts.settings_failed(version, live, restarted=True)
    except Exception as exc:
        logger.warning("settings alert failed (%s)", type(exc).__name__)


def suggestions_written(token: str, kind: str, suggester: Suggester | None) -> bool:
    """Whether a version that turns suggested answers on can write them: a reader key and a model.

    The version's own switch is checked by the caller. A key alone never sends a team member's
    reply to the model provider; the switch does.

    Without it nothing is counted either, so no hand-off code or edited draft is kept for a
    writer that does not exist, and a key added later does not write a backlog.
    """
    return bool(token) and (suggester is not None or kind != "example-keywords")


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
    host_steps: HostSteps | None = None,
    suggester: Suggester | None = None,
    embedder: Embedder | None = None,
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
        hand_written: Sequence[KnowledgeEntry] = ()
        synced: Sequence[KnowledgeEntry] = ()
        stopwords = DEFAULT_STOPWORDS
        versions = SqlAlchemySettingsVersions(engine, clock=now)
        answer_versions = SqlAlchemyApprovedAnswers(engine, clock=now)
        file_config: ClientConfig | None = None
        settings_mapping: Mapping[str, Any] = {}
        digest = ""
        if config is None or handlers is None:
            from inbox_core.examples.demo import EXAMPLE_DIR, EXAMPLE_STOPWORDS

            config_path = source.get("INBOX_CORE_CONFIG", "").strip()
            knowledge_path = source.get("INBOX_CORE_KNOWLEDGE", "").strip()
            if config is None:
                path = Path(config_path or EXAMPLE_DIR / "client.toml")
                file_config = load_config(path)
                config = file_config
                settings_mapping = read_config_mapping(path)
                digest = file_digest(settings_mapping)
            if knowledge_path:
                entries = load_markdown_knowledge(Path(knowledge_path))
                hand_written, synced = split_layers(
                    entries,
                    knowledge_file=Path(knowledge_path),
                    sources=config.knowledge.sources if config is not None else (),
                )
            else:
                entries = load_markdown_knowledge(EXAMPLE_DIR / "knowledge.md")
                hand_written, synced = entries, ()
                stopwords = EXAMPLE_STOPWORDS
        if config is None:  # pragma: no cover - a config is loaded above when none is given
            raise SettingsError("no client configuration")
        # The knowledge in three layers, the middle one read from the database on every worker.
        embedding_model = source.get("INBOX_CORE_EMBEDDING_MODEL", "").strip()
        if embedder is None and embedding_model:
            from inbox_core.adapters.litellm import (
                EMBEDDING_TIMEOUT,
                LiteLLMEmbedder,
                client_id,
            )

            embedder = LiteLLMEmbedder(
                model=embedding_model,
                api_base=source.get("INBOX_CORE_MODEL_API_BASE", "").strip() or None,
                api_key=source.get("INBOX_CORE_MODEL_API_KEY", "").strip() or None,
                timeout=model_timeout(source.get("INBOX_CORE_EMBEDDING_TIMEOUT", ""))
                or EMBEDDING_TIMEOUT,
                client_id=client_id(config),
            )
        knowledge = LiveKnowledge(
            hand_written, synced, answers=answer_versions, stopwords=stopwords, embedder=embedder
        )
        kind = source.get("INBOX_CORE_CLASSIFIER", "litellm").strip()
        if kind not in ("litellm", "example-keywords"):
            raise SettingsError("INBOX_CORE_CLASSIFIER must be litellm or example-keywords")
        injected_classifier, injected_handlers = classifier, handlers
        model_name = ""
        api_base = ""
        if kind == "litellm":
            from inbox_core.adapters.litellm import DEFAULT_MODEL

            model_name = source.get("INBOX_CORE_MODEL", "").strip() or DEFAULT_MODEL
            api_base = source.get("INBOX_CORE_MODEL_API_BASE", "").strip()
        sink = ChatwootReplySink(api, sleep=sleep or time.sleep)
        steps = host_steps if host_steps is not None else host_steps_from_env(source)
        handoff = ChatwootHandOff(
            api,
            assignee_id=settings.assignee_id,
            routed=RouteLabels(steps) if steps is not None else None,
        )
        overrides = mode_overrides(source)

        def make_generator(cfg: ClientConfig) -> Generator:
            if kind == "example-keywords":
                return ExtractiveGenerator()
            from inbox_core.adapters.litellm import GENERATOR_TIMEOUT, LiteLLMGenerator, client_id

            return LiteLLMGenerator(
                model=model_name,
                api_base=api_base or None,
                api_key=source.get("INBOX_CORE_MODEL_API_KEY", "").strip() or None,
                # Unset keeps the call's own default wait.
                timeout=model_timeout(source.get("INBOX_CORE_MODEL_TIMEOUT", ""))
                or GENERATOR_TIMEOUT,
                client_id=client_id(cfg),
            )

        def make_suggestion_writer(cfg: ClientConfig, reader_key: str) -> SuggestionWriter:
            """The writer one version that has suggested answers on runs with."""
            model = suggester
            if model is None:
                from inbox_core.adapters.litellm import (
                    SUGGESTER_TIMEOUT,
                    LiteLLMSuggester,
                    client_id,
                )

                model = LiteLLMSuggester(
                    model=model_name,
                    api_base=api_base or None,
                    api_key=source.get("INBOX_CORE_MODEL_API_KEY", "").strip() or None,
                    timeout=model_timeout(source.get("INBOX_CORE_MODEL_TIMEOUT", ""))
                    or SUGGESTER_TIMEOUT,
                    client_id=client_id(cfg),
                )
            return SuggestionWriter(
                suggestions=store,
                store=store,
                suggester=model,
                evidence=ChatwootEvidence(
                    ChatwootApi(
                        settings.chatwoot_url, settings.account_id, reader_key, transport=transport
                    )
                ),
                config=lambda: service.config,
                cipher=cipher,
                retriever=lambda: knowledge,
                clock=now,
            )

        def assemble(
            cfg: ClientConfig,
            extra: Sequence[KnowledgeEntry] = (),
            approved: Sequence[KnowledgeEntry] | None = None,
            replaced: Mapping[str, str] | None = None,
        ) -> Assembled:
            """Everything one version of the settings builds; nothing is started or sent.

            ``extra`` entries are added to the knowledge the default handlers answer from, for
            a trial of a suggested answer, and ``approved`` replaces the approved answers (with
            ``replaced``, the hand-written entries they take over), for the known questions of a
            change not saved yet; handlers a caller injected are used
            as they are.
            """
            generator = make_generator(cfg)
            built_classifier: TriageClassifier
            if kind == "example-keywords":
                from inbox_core.examples.demo import KeywordClassifier

                built_classifier = injected_classifier or KeywordClassifier()
            else:
                from inbox_core.adapters.litellm import CLASSIFIER_TIMEOUT, LiteLLMClassifier

                key = source.get("INBOX_CORE_MODEL_API_KEY", "").strip() or None
                timeout = model_timeout(source.get("INBOX_CORE_MODEL_TIMEOUT", ""))
                built_classifier = injected_classifier or LiteLLMClassifier(
                    cfg,
                    model=model_name,
                    api_base=api_base or None,
                    api_key=key,
                    timeout=timeout or CLASSIFIER_TIMEOUT,
                )
            answers_from: LiveKnowledge | KnowledgeView = knowledge
            if extra or approved is not None:
                answers_from = knowledge.preview(
                    [*(knowledge.approved if approved is None else approved), *extra],
                    replaced if approved is not None else None,
                )
            built_handlers = injected_handlers or default_handlers(cfg, answers_from, generator)
            built_history: ChatwootHistory | None = None
            # Notification addresses and the history token are read here, so a secret saved by
            # the console reaches the next version built without a restart.
            secrets = secret_layer.env()
            if cfg.history.enabled:
                token = secrets.get(HISTORY_TOKEN, "").strip() or settings.history_token
                if not token:
                    if secret_layer.unreachable:
                        raise BrokerUnreachableError("the step broker could not be reached")
                    raise HistoryTokenMissingError(
                        [
                            "history reading needs its token, CHATWOOT_HISTORY_TOKEN: an agent's, "
                            "because a bot's may not list messages. Type it under Limits on the "
                            "Assistant page, or have the team that runs inbox-core run the seed "
                            "with history on"
                        ]
                    )
                built_history = ChatwootHistory(
                    ChatwootApi(
                        settings.chatwoot_url,
                        settings.account_id,
                        token,
                        transport=transport,
                    )
                )
            counted: SuggestionStore | None = None
            writer: SuggestionWriter | None = None
            if cfg.suggestions.enabled:
                # The reader key is History reading's: one agent's token, from the secret store
                # (typed with the draft or saved earlier) or the process's environment.
                reader_key = secrets.get(HISTORY_TOKEN, "").strip() or settings.history_token
                if not reader_key:
                    if secret_layer.unreachable:
                        raise BrokerUnreachableError("the step broker could not be reached")
                    raise SuggestionsKeyMissingError(
                        [
                            "suggested answers need the reader key, CHATWOOT_HISTORY_TOKEN: an "
                            "agent's, because a bot's may not list messages. Type it under "
                            "Suggested answers, or have the team that runs inbox-core run the "
                            "seed with suggestions on"
                        ]
                    )
                if suggestions_written(reader_key, kind, suggester):
                    counted = store
                    writer = make_suggestion_writer(cfg, reader_key)
                else:
                    logger.info("suggested answers are not written (no model)")
            try:
                built_notifications = chatwoot_notifications(settings, cfg, secrets)
            except ConfigError as exc:
                if secret_layer.unreachable:
                    raise BrokerUnreachableError("the step broker could not be reached") from exc
                raise
            return Assembled(
                classifier=built_classifier,
                handlers=built_handlers,
                notifications=built_notifications,
                alerts=operator_alerts(cfg, source, store),
                history=built_history,
                fallback=Delivery(
                    sink,
                    # The service gives each fallback its conversation's own mode.
                    mode=delivery_modes(cfg, source).resolve().mode,
                    caps=fallback_caps,
                ),
                suggestions=counted,
                suggestion_writer=writer,
            )

        audit_path = source.get("INBOX_CORE_AUDIT_PATH", "").strip()
        status_path = source.get("INBOX_CORE_KNOWLEDGE_STATUS", "").strip()
        requests_path = source.get("INBOX_CORE_SOURCE_REQUESTS", "").strip()
        identity_path = source.get("INBOX_CORE_IDENTITY_REQUESTS", "").strip()
        model_console = model_console_from_env(source, parameter_store)
        secret_layer = SecretLayer(source, steps)
        audit = audit or (JsonlAuditSink(audit_path) if audit_path else LoggingAuditSink())
        fallback_caps = InMemorySendCaps.from_policy(config.delivery)

        settings_live: list[LiveSettings] = []

        def make_pipeline(cfg: ClientConfig, built: Assembled, trail: AuditSink) -> Pipeline:
            return Pipeline(
                config=cfg,
                classifier=built.classifier,
                handlers=built.handlers,
                sink=sink,
                store=store,
                notifier=LoggingNotifier(),
                audit=trail,
                handoff_actions=handoff,
                notifications=built.notifications,
                alerts=built.alerts,
                history=built.history,
                mode_override=overrides,
                # Machine mail (an out-of-office reply, a notification from a
                # no-reply address, bulk mail) is dropped before any other guard:
                # it needs neither an answer nor a person, whatever its size.
                guards=(AutoSubmittedGuard(), AutomatedSenderGuard(), *default_guards()),
                # Every reply staff make reaches the service: in Chatwoot, and from
                # Meta's apps as echoes (inbox_core.chatwoot.webhook).
                sees_person_replies=True,
                suggestions=built.suggestions,
                quick_replies=QuickReplies(
                    store=store,
                    entries=knowledge.by_id,
                    # A menu's values name the settings version it was posted under.
                    version=lambda: settings_live[0].running if settings_live else running,
                    # Built when a tap needs the model, so a key changed at run time is used.
                    generator=lambda: make_generator(pipeline.config),
                    clock=now,
                ),
                answer_uses=lambda ids: approved_answers.record_citations(ids),
                clock=now,
            )

        running = 0
        if file_config is not None:
            # The files are version 1, or a new version when the client file's
            # settings or the golden set file's cases changed since the last
            # import; a console change survives a restart that finds them as
            # they were.
            golden, golden_digest = golden_file_cases(source)
            before = versions.current()
            try:
                imported = versions.import_file(
                    settings_mapping, digest, golden=golden, golden_digest=golden_digest
                )
                if imported is not None and before is not None:
                    follow_file_bot(steps, before.mapping, imported.mapping)
            except SettingsRejected as exc:
                # The file is valid or it would not have loaded; a screen that
                # refuses it must not stop the service.
                logger.warning("the client file was not imported (%s)", "; ".join(exc.problems))
        unusable: list[int] = []
        outage = False
        candidates: Iterable[tuple[ClientConfig, int]] = (
            settings_candidates(versions, file_config, unusable)
            if file_config is not None
            else [(config, 0)]
        )
        for config, running in candidates:
            fallback_caps.retune(config.delivery)
            try:
                built = assemble(config)
                pipeline = make_pipeline(config, built, audit)
            except Exception as exc:
                if running == 0:
                    raise
                # A broker outage is not a verdict on the version: catch_up tries it again.
                outage = outage or isinstance(exc, BrokerUnreachableError)
                # A version that validates but does not build here (a token this
                # host lacks, a handler that no longer fits) changes nothing: try
                # the next newest version that builds, else the file, and leave it
                # to be restored or replaced.
                logger.warning(
                    "settings version %d could not be built (%s)", running, type(exc).__name__
                )
                unusable.append(running)
                continue
            break
        if unusable:
            # One alert for the newest version the restart skipped, whatever its reason.
            tell_operator_of(max(unusable), running, built.alerts)
        modes = pipeline.modes

        def trial_of(question: str, entry: KnowledgeEntry, cfg: ClientConfig) -> TrialAnswer:
            """The existing Try a message path, over the knowledge plus ``entry``."""
            found = make_pipeline(cfg, assemble(cfg, (entry,)), InMemoryAuditSink()).try_message(
                question
            )
            held_back = found.outcome in ("would_hand_off", "would_skip", "would_drop")
            return TrialAnswer(
                reply=found.reply,
                handed_off=held_back,
                reason=found.reason if held_back else "",
                cited=tuple(e.id for e in found.knowledge if e.used),
            )

        def known_questions(
            cfg: ClientConfig, approved: Sequence[KnowledgeEntry], replaced: Mapping[str, str]
        ) -> list[str]:
            """The known questions asked with these approved answers: what each found wrong."""
            return list(
                known_question_problems(
                    cfg,
                    lambda c, text: make_pipeline(
                        c, assemble(c, approved=approved, replaced=replaced), InMemoryAuditSink()
                    ).try_message(text),
                )
            )

        approved_answers = ApprovedAnswers(
            answer_versions,
            knowledge,
            config=lambda: service.config,
            known_questions=known_questions,
            clock=now,
        )
        suggestion_admin = SuggestionAdmin(
            store,
            config=lambda: service.config,
            cipher=cipher,
            home=approved_answers,
            trial=lambda question, entry: trial_of(question, entry, service.config),
            clock=now,
        )
        service = ChatwootService(
            settings=settings,
            config=config,
            pipeline=pipeline,
            store=store,
            api=api,
            handoff=handoff,
            fallback_delivery=built.fallback,
            source_titles=LiveTitles(knowledge),
            audit_reader=console_audit_reader(audit),
            operator_alerts=built.alerts,
            knowledge_status=Path(status_path) if status_path else None,
            knowledge_changed=source.get("INBOX_CORE_KNOWLEDGE_CHANGED", "").strip(),
            source_requests=source_requests_for(requests_path, config),
            identity_requests=identity_requests_for(identity_path, config),
            model_console=model_console,
            suggestions=built.suggestions,
            suggestion_writer=built.suggestion_writer,
            suggestion_admin=suggestion_admin,
            approved_answers=approved_answers,
            knowledge=knowledge,
            submit=submit or thread_submit,
            sleep=sleep or time.sleep,
            clock=seconds,
        )

        def apply_to_service(cfg: ClientConfig, parts: Assembled) -> None:
            fallback_caps.retune(cfg.delivery)
            service.reload(
                cfg,
                parts.fallback,
                source_requests=source_requests_for(requests_path, cfg),
                identity_requests=identity_requests_for(identity_path, cfg),
                operator_alerts=parts.alerts,
                suggestions=parts.suggestions,
                suggestion_writer=parts.suggestion_writer,
            )

        if file_config is not None:
            live = LiveSettings(
                versions=versions,
                pipeline=pipeline,
                assemble=assemble,
                draft_pipeline=lambda cfg, parts: make_pipeline(cfg, parts, InMemoryAuditSink()),
                apply_to_service=apply_to_service,
                judge=lambda cfg: judge_for(cfg, source, kind, model_name, api_base),
                knowledge=LiveEntries(knowledge),
                golden_runs=GoldenRuns(engine, clock=now),
                overrides=pipeline.modes.override,
                running=running,
                failed=versions.latest_number()
                if running != versions.latest_number() and not outage
                else 0,
                host_steps=steps,
                secret_layer=secret_layer,
                reader_key_held=lambda: bool(
                    secret_layer.env().get(HISTORY_TOKEN, "").strip() or settings.history_token
                ),
            )
            live.use_alerts(built.alerts)
            settings_live.append(live)
            service.use_live_settings(live)
        every = (*modes.override.every_mode(), *modes.client.every_mode())
        if all(mode is DeliveryMode.OFF for mode in every):
            logger.warning("delivery mode is off: nothing will be sent or drafted")
        elif modes.strictest() is DeliveryMode.OFF:
            logger.warning("delivery mode is off for some channels or inboxes")
    except BaseException:
        # Nothing else holds the engine yet; do not leak its connections.
        engine.dispose()
        raise
    return ServiceParts(service, pipeline, store, api, built.suggestion_writer)
