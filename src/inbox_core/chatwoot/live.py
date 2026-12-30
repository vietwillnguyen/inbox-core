"""The settings the service runs under, as versions it can change while it runs.

:class:`LiveSettings` keeps the numbered versions in the service's database
(:mod:`inbox_core.settings_versions`) and the version the service is running.
It does five things:

- **Catch up.** Every message and every console read first compares the
  database's newest version number with the one this process runs. A process
  that is behind builds the newer version and swaps it in, so a publish through
  one worker reaches every worker with its next message, in seconds.
- **Swap in place.** A new version rebuilds the classifier and its prompt, the
  handlers, the notifications, the operator alerts, the history reader and the
  fallback delivery, and replaces them as one unit
  (:meth:`inbox_core.pipeline.Pipeline.reload`,
  :meth:`inbox_core.chatwoot.service.ChatwootService.reload`). The store, the
  guards, the conversation leases, the send caps' counts and the hand-off
  actions are the ones already running. A message being handled finishes under
  the version it began with.
- **Fail closed.** A version that cannot be built changes nothing: the service
  keeps the version it runs, tells the operator once, and does not try that
  version again until a newer one exists.
- **Check before saving.** A draft is validated whole, checked
  (:mod:`inbox_core.settings_checks`), and only then saved as the next version
  from the base the author named, with its golden cases. A draft that names
  no golden cases is checked and saved with the cases of the version it
  replaces, so an editor that never shows them cannot drop them.
- **Golden set before answering more.** A draft that lets the assistant answer
  more on its own than the running version is saved only once a golden-set
  run of that exact draft, its settings and cases, has passed. Until then a
  publish or restore of it starts that run (or joins it) and is held
  (:class:`PublishHeld`); the same publish sent again after the pass is saved.
  A draft that widens nothing is saved at once.

Nothing here logs a setting's value or a message. Errors are logged by type.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from typing import Any

from inbox_core.alerts import OperatorAlerts
from inbox_core.chatwoot.host_steps import (
    BrokerUnreachableError,
    HostSteps,
    SecretLayer,
    Step,
    StepFailed,
    plan_steps,
    secret_problems_for,
)
from inbox_core.config import ClientConfig, ConfigError, migrate_retired_settings
from inbox_core.delivery import Delivery, ModeSettings
from inbox_core.evals.judge import Judge
from inbox_core.golden_runs import GoldenBusy, GoldenRuns
from inbox_core.handlers import Handler, HandlerRegistry, HandlerRequest, HandlerResult
from inbox_core.history import HistoryReader
from inbox_core.knowledge import KnowledgeEntry
from inbox_core.notify import Notifications
from inbox_core.pipeline import Pipeline
from inbox_core.settings_checks import (
    CheckReport,
    CheckResult,
    answer_checks_of,
    check_code,
    check_draft,
    check_golden,
)
from inbox_core.settings_versions import (
    SettingsConflict,
    SettingsRejected,
    SettingsSource,
    SettingsVersion,
    SqlAlchemySettingsVersions,
    summarise,
)
from inbox_core.suggestions import SuggestionStore, SuggestionWriter
from inbox_core.triage import TriageClassifier
from inbox_core.trial import Trial

__all__ = [
    "Assembled",
    "LiveSettings",
    "PublishHeld",
    "PublishRefused",
    "RegistryHandler",
    "SideChanges",
    "draft_digest",
    "file_digest",
    "stamp_suggestions",
]

logger = logging.getLogger("inbox_core.chatwoot")


def file_digest(mapping: Mapping[str, Any]) -> str:
    """The digest that says whether a client file's settings are the ones already imported.

    It is taken over the parsed settings, not the file's bytes, so a comment or
    a change of layout is not a new version that would undo console changes.
    """
    text = json.dumps(mapping, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def draft_digest(mapping: Mapping[str, Any], golden_cases: Sequence[Mapping[str, Any]]) -> str:
    """The digest that identifies a draft: its settings and the golden cases it is tested with.

    A golden-set run carries it, so a pass is known to be for exactly this draft.
    """
    # Who confirmed the privacy wording, and when, is stamped at publish: a pass for the draft
    # as checked must still hold for the draft as saved.
    suggestions = mapping.get("suggestions")
    if isinstance(suggestions, Mapping):
        mapping = {
            **mapping,
            "suggestions": {
                k: v for k, v in suggestions.items() if k not in ("confirmed_by", "confirmed_at")
            },
        }
    text = json.dumps(
        [mapping, list(golden_cases)], sort_keys=True, default=str, ensure_ascii=False
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Assembled:
    """Everything one version of the settings builds."""

    classifier: TriageClassifier
    handlers: HandlerRegistry
    notifications: Notifications | None
    alerts: OperatorAlerts | None
    history: HistoryReader | None
    fallback: Delivery
    suggestions: SuggestionStore | None = None
    """Where people's replies are counted; ``None`` when this version writes no suggestions."""
    suggestion_writer: SuggestionWriter | None = None


@dataclass(frozen=True)
class SideChanges:
    """What a publish changes outside the version: the bot's inboxes and secrets typed with it."""

    inboxes: Mapping[int, bool]
    secrets: Mapping[str, str] = field(default_factory=dict, repr=False)


class PublishRefused(Exception):  # noqa: N818 - a refusal the console explains, not an error
    """A draft was not saved: ``status`` is the HTTP status and ``data`` what the console shows."""

    def __init__(self, status: int, error: str, data: Mapping[str, Any] | None = None) -> None:
        super().__init__(error)
        self.status = status
        self.error = error
        self.data = dict(data or {})


class PublishHeld(Exception):  # noqa: N818 - a wait the console shows, not an error
    """A draft that lets the assistant answer more was not saved: it waits for a golden-set run.

    ``run`` is the run of this draft that started or was already going, and
    ``report`` the draft's check report. Nothing was saved.
    """

    def __init__(self, run: Mapping[str, Any], report: CheckReport) -> None:
        super().__init__("The publish waits for the golden-set test")
        self.run = dict(run)
        self.report = report


class RegistryHandler:
    """One handler that gives each category to the handler the registry names for it."""

    name = "registry"

    def __init__(self, registry: HandlerRegistry) -> None:
        self._registry = registry

    def handle(self, request: HandlerRequest) -> HandlerResult:
        """Answer with the handler registered for the request's category."""
        return self._registry.for_category(request.decision.category).handle(request)


class LiveSettings:
    """The running version of a client's settings, and the way to change it."""

    def __init__(
        self,
        *,
        versions: SqlAlchemySettingsVersions,
        pipeline: Pipeline,
        assemble: Callable[[ClientConfig], Assembled],
        draft_pipeline: Callable[[ClientConfig, Assembled], Pipeline],
        apply_to_service: Callable[[ClientConfig, Assembled], None],
        judge: Callable[[ClientConfig], Judge | None],
        knowledge: Mapping[str, KnowledgeEntry],
        golden_runs: GoldenRuns | None = None,
        overrides: ModeSettings | None = None,
        running: int = 0,
        failed: int = 0,
        host_steps: HostSteps | None = None,
        secret_layer: SecretLayer | None = None,
        reader_key_held: Callable[[], bool] = lambda: False,
    ) -> None:
        self._versions = versions
        self._pipeline = pipeline
        self._assemble = assemble
        self._draft_pipeline = draft_pipeline
        self._apply_to_service = apply_to_service
        self._judge = judge
        self._knowledge = knowledge
        self._running = running
        self._failed = failed
        self._alerts: OperatorAlerts | None = None
        self._lock = threading.Lock()
        self._golden_runs = golden_runs
        self._overrides = overrides or ModeSettings()
        self._host_steps = host_steps
        self._secret_layer = secret_layer
        self._reader_key_held_by = reader_key_held

    # ---- what is running -------------------------------------------------------------

    @property
    def running(self) -> int:
        """The version number this process runs; 0 for a file that was never versioned."""
        return self._running

    @property
    def config(self) -> ClientConfig:
        """The settings this process runs under."""
        return self._pipeline.config

    def use_alerts(self, alerts: OperatorAlerts | None) -> None:
        """Where a version that cannot be built is reported."""
        self._alerts = alerts

    def catch_up(self) -> None:
        """Run the newest version, if this process is behind. Never raises.

        One read of the newest version number; a rebuild only when it differs
        from the running one and the newest has not already failed to build.
        """
        try:
            newest = self._versions.latest_number()
        except Exception as exc:
            logger.warning("settings version could not be read (%s)", type(exc).__name__)
            return
        if newest in (self._running, self._failed, 0):
            return
        with self._lock:
            if newest in (self._running, self._failed):
                return
            self._load(newest)

    def _load(self, number: int) -> bool:
        version = self._versions.get(number)
        if version is None:
            return False
        try:
            self.apply(version)
        except BrokerUnreachableError:
            logger.warning(
                "settings version %d needs a secret and the step broker is unreachable; "
                "will try again, still running version %d",
                number,
                self._running,
            )
            return False
        except Exception as exc:
            self._failed = number
            logger.warning(
                "settings version %d could not be built (%s); still running version %d",
                number,
                type(exc).__name__,
                self._running,
            )
            self._tell_operator(number)
            return False
        return True

    def _tell_operator(self, number: int) -> None:
        if self._alerts is None:
            return
        try:
            self._alerts.settings_failed(number, self._running)
        except Exception as exc:
            logger.warning("settings alert failed (%s)", type(exc).__name__)

    def apply(self, version: SettingsVersion) -> None:
        """Build ``version`` and swap it in. Raises, changing nothing, if it cannot be built."""
        config = ClientConfig.from_mapping(version.mapping, f"settings version {version.number}")
        built = self._assemble(config)
        self._pipeline.reload(
            config=config,
            classifier=built.classifier,
            handlers=built.handlers,
            notifications=built.notifications,
            alerts=built.alerts,
            history=built.history,
            suggestions=built.suggestions,
        )
        self._apply_to_service(config, built)
        self._alerts = built.alerts
        self._running = version.number
        self._failed = 0

    # ---- reading -----------------------------------------------------------------------

    def view(self) -> dict[str, Any]:
        """The running version with its settings and golden cases."""
        self.catch_up()
        current = self._versions.get(self._running) if self._running else None
        golden = [dict(case) for case in current.golden] if current else []
        imported = self._versions.golden_file_import()
        return {
            "version": self._running,
            "newest": self._versions.latest_number(),
            "settings": migrate_retired_settings(current.mapping) if current else {},
            "golden_cases": golden,
            "author": current.author if current else "",
            "at": current.created_at.isoformat() if current else "",
            "note": current.note if current else "",
            "source": current.source if current else "",
            "golden_set": bool(golden),
            # Where the tests came from, so the Test page can say so: the import's
            # version and time, and whether the running tests are still the file's.
            "golden_file": (
                {
                    "version": imported.number,
                    "at": imported.created_at.isoformat(),
                    "unchanged": current is not None
                    and [dict(c) for c in imported.golden] == golden,
                }
                if imported
                else None
            ),
            "overrides": self.overrides(),
        }

    def _golden_of(self, number: int) -> tuple[Mapping[str, Any], ...]:
        """The golden cases of version ``number``; none for the unversioned file."""
        version = self._versions.get(number) if number else None
        return version.golden if version else ()

    def overrides(self) -> dict[str, Any]:
        """The host's delivery-mode override, which wins over every version and is read-only.

        Only what the host set: ``mode`` for every channel, and ``channels`` and
        ``inboxes`` entries. Empty when the host overrides nothing.
        """
        shown: dict[str, Any] = {}
        if self._overrides.mode is not None:
            shown["mode"] = self._overrides.mode.value
        tables = (("channels", self._overrides.channels), ("inboxes", self._overrides.inboxes))
        for name, table in tables:
            if table:
                shown[name] = {key: mode.value for key, mode in sorted(table.items())}
        return shown

    def versions(self, limit: int = 200) -> list[dict[str, Any]]:
        """The versions newest first, without their settings."""
        return summarise(self._versions.history(limit))

    def get(self, number: int) -> SettingsVersion | None:
        """One version, with its settings."""
        return self._versions.get(number)

    # ---- the checks' view of a draft ------------------------------------------------------

    def dry_build(self, config: ClientConfig) -> None:
        """Build every part ``config`` needs and throw them away."""
        built = self._assemble(config)
        built.handlers.validate(config)
        if config.history.enabled and built.history is None:
            raise ConfigError(["history.turns is set, but this service has no history reader"])

    def trial(self, config: ClientConfig, text: str) -> Trial:
        """``text`` as a dry run through a pipeline built from ``config``."""
        return self._draft_pipeline(config, self._assemble(config)).try_message(text)

    def classifier(self, config: ClientConfig) -> TriageClassifier:
        """The draft's classifier."""
        return self._assemble(config).classifier

    def handler(self, config: ClientConfig) -> Handler:
        """One handler over the draft's handlers."""
        return RegistryHandler(self._assemble(config).handlers)

    def judge(self, config: ClientConfig) -> Judge | None:
        """The groundedness judge, if the service has one."""
        return self._judge(config)

    def knowledge(self) -> Mapping[str, KnowledgeEntry]:
        """The knowledge the answers are judged against."""
        return self._knowledge

    # ---- changing -------------------------------------------------------------------------

    def check(
        self,
        mapping: Mapping[str, Any],
        *,
        golden_cases: Sequence[Mapping[str, Any]] | None = None,
    ) -> CheckReport:
        """Run the code checks and known questions on a draft, and fit its golden cases.

        ``golden_cases`` are the draft's, None for the running version's. Saves nothing.
        """
        self.catch_up()
        cases = self._golden_of(self._running) if golden_cases is None else golden_cases
        _, report = check_draft(mapping, live=self.config, runtime=self, golden=cases)
        return report

    def digest(
        self,
        mapping: Mapping[str, Any],
        *,
        golden_cases: Sequence[Mapping[str, Any]] | None = None,
    ) -> str:
        """The :func:`draft_digest` of a draft; ``golden_cases`` None for the running version's."""
        cases = self._golden_of(self._running) if golden_cases is None else golden_cases
        return draft_digest(mapping, cases)

    def start_golden(
        self,
        mapping: Mapping[str, Any],
        *,
        golden_cases: Sequence[Mapping[str, Any]] | None = None,
        report: CheckReport | None = None,
    ) -> dict[str, Any]:
        """Start the golden-set test on a draft in the background; one at a time.

        The test takes minutes and a tunnel in front of the service ends a
        request after about 100 seconds, so the console starts it here and polls
        :meth:`golden_run`. The record is in the database, so any worker answers
        the poll; one test goes at a time for the whole client. The run carries
        the digest of the draft it tests and its start time, so another tab can
        tell whether it is the draft on screen. ``golden_cases`` are the draft's,
        None for the running version's. ``report`` is the check just made of the draft: the
        run keeps what its known questions got rather than asking them again.
        """
        cases = tuple(self._golden_of(self._running) if golden_cases is None else golden_cases)
        config, code = check_code(mapping, self, cases)
        if config is None:
            raise PublishRefused(
                422, "The draft does not pass its code checks", CheckReport((code,)).as_data()
            )
        runs = self._golden_runs
        if runs is None:
            raise PublishRefused(404, "This service keeps no golden-set test runs")
        try:
            return self._start_run(runs, draft_digest(mapping, cases), config, cases, report)
        except GoldenBusy as busy:
            raise PublishRefused(
                409, "A golden-set test is already running", {"golden_run": busy.run}
            ) from None

    def _start_run(
        self,
        runs: GoldenRuns,
        digest: str,
        config: ClientConfig,
        cases: Sequence[Mapping[str, Any]],
        report: CheckReport | None = None,
    ) -> dict[str, Any]:
        """Record a run and score it in a thread. Raises :class:`GoldenBusy` if one goes."""
        started = runs.start(digest)
        # A new thread starts with an empty context, which would lose the secrets typed
        # with the draft; the copy carries them.
        threading.Thread(
            target=contextvars.copy_context().run,
            args=(self._run_golden, runs, started["id"], config, tuple(cases), report),
            name="golden-test",
            daemon=True,
        ).start()
        return started

    def _require_golden(
        self,
        mapping: Mapping[str, Any],
        config: ClientConfig,
        cases: Sequence[Mapping[str, Any]],
        report: CheckReport,
    ) -> None:
        """Return only if a golden-set run of this exact draft has passed; otherwise hold it.

        Raises :class:`PublishHeld` with the run of this draft it started, or
        joined when one was already going; :class:`PublishRefused` with 409
        while another draft's run goes, so no second billed run starts, and
        with 422 when this service keeps no runs to test it with.
        """
        runs = self._golden_runs
        if runs is None:
            raise PublishRefused(
                422,
                "This change lets the assistant answer more on its own, and this service "
                "cannot run the golden-set test it must pass first",
                report.as_data(),
            )
        # The cases the draft is saved with, so a pass is for exactly what goes live.
        digest = draft_digest(mapping, cases)
        if runs.passed(digest):
            return
        try:
            run = self._start_run(runs, digest, config, cases, report)
        except GoldenBusy as busy:
            if busy.run["digest"] != digest:
                raise PublishRefused(
                    409,
                    "A golden-set test of another draft is running",
                    {**report.as_data(), "golden_run": busy.run},
                ) from None
            run = busy.run
        raise PublishHeld(run, report)

    def _run_golden(
        self,
        runs: GoldenRuns,
        run_id: str,
        config: ClientConfig,
        cases: Sequence[Mapping[str, Any]],
        report: CheckReport | None,
    ) -> None:
        try:
            result = check_golden(config, self, cases)
        except Exception as exc:  # the run must end, or the next test is refused until it expires
            logger.warning("golden-set test stopped (%s)", type(exc).__name__)
            result = CheckResult("golden_set", "failed", "The golden-set test stopped.")
        answers = answer_checks_of(report) if report else ()
        runs.finish(
            run_id,
            {
                "name": result.name,
                "status": result.status,
                "detail": result.detail,
                "problems": list(result.problems),
                "cases": [dict(row) for row in result.cases],
                "answer_checks": [dict(row) for row in answers],
            },
        )

    def golden_run(self, run_id: str) -> dict[str, Any] | None:
        """A background golden-set run's state and result, or None for an unknown id."""
        return self._golden_runs.get(run_id) if self._golden_runs else None

    def last_tests(self) -> dict[str, Any]:
        """The newest finished test run, and the digest of the running version's tests.

        The console says a row's result is for the tests on screen when the run's digest is the
        digest of the draft it last checked, or this one when the draft holds no change.
        """
        runs = self._golden_runs
        running = self.view()
        return {
            "last_run": runs.latest() if runs else None,
            "digest": self.digest(running["settings"], golden_cases=running["golden_cases"]),
        }

    def try_message(
        self, mapping: Mapping[str, Any], text: str, *, channel_kind: str = "", inbox: str = ""
    ) -> tuple[Trial, str]:
        """A typed message as a dry run on a draft, and where its mode was set.

        The draft must pass its code checks. Nothing is sent, saved or audited.
        """
        config, code = check_code(mapping, self)
        if config is None:
            raise PublishRefused(
                422,
                "The draft does not pass its code checks",
                CheckReport((code,)).as_data(),
            )
        pipeline = self._draft_pipeline(config, self._assemble(config))
        trial = pipeline.try_message(text, channel_kind=channel_kind, inbox=inbox)
        return trial, pipeline.mode_for(channel_kind, inbox).origin()

    def save(
        self,
        mapping: Mapping[str, Any],
        *,
        base: int,
        author: str,
        note: str,
        source: SettingsSource = "console",
        golden_cases: Sequence[Mapping[str, Any]] | None = None,
        side: SideChanges | None = None,
    ) -> tuple[SettingsVersion, CheckReport, bool]:
        """Check a draft and, if it passes, save and run it as version ``base + 1``.

        ``golden_cases`` are saved with it; None keeps the base version's.
        The steps outside the version (the bot's name and icon, which inboxes
        it answers, the secrets typed with the draft) run after the checks pass
        and before the version is saved; one that fails refuses the publish and
        saves nothing. Returns the version, the report and whether this process
        now runs it. Raises :class:`PublishRefused` for a stale base (409), a
        draft that cannot be saved or a check that failed (422), or a step that
        failed (502). A draft that lets the assistant answer more is saved only
        after a golden-set run of it passed, and raises :class:`PublishHeld`
        until then (:meth:`_require_golden`). How the golden cases fit the draft
        never refuses it by itself; a run of cases that do not fit fails.
        """
        self.catch_up()
        try:
            self._versions.check_base(base)
        except SettingsConflict as conflict:
            raise _stale(conflict) from None
        cases = self._golden_of(base) if golden_cases is None else golden_cases
        typed = dict(side.secrets) if side else {}
        with self.typing(typed):
            config, report = check_draft(mapping, live=self.config, runtime=self, golden=cases)
        if config is None or not report.passed:
            raise PublishRefused(422, "The draft did not pass its checks", report.as_data())
        self._require_confirmation(config, source)
        self._refuse_side_early(config, side, typed)
        if report.widened:
            # The golden run starts a thread, which copies the typed secrets from here.
            with self.typing(typed):
                self._require_golden(mapping, config, cases, report)
        # The checks above can take seconds; look again before a step changes anything.
        try:
            self._versions.check_base(base)
        except SettingsConflict as conflict:
            raise _stale(conflict) from None
        self._run_steps(config, side, typed)
        try:
            saved = self._versions.save(
                mapping, base=base, author=author, note=note, source=source, golden=cases
            )
        except SettingsConflict as conflict:
            raise _stale(conflict) from None
        except SettingsRejected as rejected:
            raise PublishRefused(
                422, "The draft cannot be saved", {"problems": list(rejected.problems)}
            ) from None
        with self._lock:
            live = self._load(saved.number)
        return saved, report, live

    def typing(self, typed: Mapping[str, str]) -> AbstractContextManager[None]:
        """Let the checks build with the secrets typed in the draft."""
        return self._secret_layer.typing(typed) if self._secret_layer else nullcontext()

    def _require_confirmation(self, config: ClientConfig, source: SettingsSource) -> None:
        """Refuse turning suggested answers on without a recorded privacy confirmation.

        Only the step from off to on asks: a version that keeps it on, or a client file's own
        switch, was confirmed or chosen by the deployer. A restore never turns it on, however
        the old version read, because the confirmation is about today's published wording.
        """
        if not config.suggestions.enabled or self.config.suggestions.enabled:
            return
        if source != "restore" and config.suggestions.confirmed_at:
            return
        raise PublishRefused(
            422,
            "Suggested answers are turned on only after you confirm the privacy wording",
            {
                "problems": [
                    "Tick that the published privacy wording says your team's replies reach the "
                    "AI model provider, then publish again. A restore cannot turn it on: turn it "
                    "on in Knowledge."
                ]
            },
        )

    def _refuse_side_early(
        self, config: ClientConfig, side: SideChanges | None, typed: Mapping[str, str]
    ) -> None:
        """Refuse a publish whose Chatwoot or secret side cannot be done, before any billed run.

        These checks call nothing, so they run before the golden-set hold: a typed secret
        the draft no longer reads must not wait minutes for a run to be refused.
        """
        problems = secret_problems_for(config, typed)
        if problems:
            raise PublishRefused(
                422, "A secret typed with the draft cannot be saved", {"problems": problems}
            )
        if self._host_steps is None and ((side and side.inboxes) or typed):
            raise PublishRefused(
                503,
                "No step broker runs here, so Chatwoot and the secret store stay as they are",
                {"problems": ["nothing was changed and no version was saved"]},
            )

    def _run_steps(
        self, config: ClientConfig, side: SideChanges | None, typed: Mapping[str, str]
    ) -> None:
        """Do what the draft changes in Chatwoot and the secret store, or refuse the publish."""
        inboxes = dict(side.inboxes) if side else {}
        steps_host = self._host_steps
        if steps_host is None:
            return
        attached: dict[int, bool] = {}
        if inboxes:
            try:
                attached = {
                    int(row["id"]): bool(row["on"]) for row in steps_host.view().get("inboxes", [])
                }
            except (StepFailed, KeyError, TypeError, ValueError) as exc:
                raise _step_refusal(exc) from None
        steps = plan_steps(
            live=self.config, draft=config, inboxes=inboxes, attached=attached, typed=typed
        )
        if not steps:
            return
        try:
            steps_host.run(steps)
        except StepFailed as failed:
            raise _step_refusal(failed) from None

    def _reader_key_held(self) -> bool:
        """Whether the server already holds the reader key, in its environment or secret store."""
        return self._reader_key_held_by()

    def chatwoot_view(self) -> dict[str, Any]:
        """Where the assistant answers, the bot's name, and which secrets are set."""
        empty: dict[str, Any] = {
            "available": False,
            "problem": "",
            "bot": None,
            "inboxes": [],
            "secrets": [],
            "reader_key": self._reader_key_held(),
        }
        if self._host_steps is None:
            empty["problem"] = (
                "This host runs no step broker, so the bot's inboxes and secrets are changed "
                "by the team that runs inbox-core."
            )
            return empty
        try:
            seen = self._host_steps.view()
            return {
                "available": True,
                "problem": "",
                "reader_key": empty["reader_key"],
                "bot": seen.get("bot") or None,
                "inboxes": [
                    {
                        "id": int(row["id"]),
                        "name": str(row.get("name", "")),
                        "channel": str(row.get("channel", "")),
                        "on": bool(row["on"]),
                    }
                    for row in seen.get("inboxes", [])
                ],
                "secrets": [
                    {
                        "name": str(row["name"]),
                        "set": bool(row["set"]),
                        "last_four": str(row.get("last_four", "")),
                    }
                    for row in seen.get("secrets", [])
                ],
            }
        except StepFailed as failed:
            empty["problem"] = failed.reason
            return empty
        except (KeyError, TypeError, ValueError):
            empty["problem"] = "The host's step broker answered with something else."
            return empty

    def routes_view(self) -> dict[str, Any]:
        """Who Chatwoot's automation rules give each row's hand-offs to, read through the broker."""
        empty: dict[str, Any] = {
            "available": False,
            "problem": "",
            "routes": {},
            "teams": [],
            "agents": [],
            "automation_path": "",
        }
        if self._host_steps is None:
            empty["problem"] = (
                "This host runs no step broker, so who a hand-off goes to is set on "
                "Chatwoot's Automation page."
            )
            return empty
        try:
            seen = self._host_steps.routes()
            return {
                "available": True,
                "problem": "",
                "routes": {
                    str(label): {
                        "kind": str(row["kind"]),
                        "id": int(row["id"]),
                        "name": str(row.get("name", "")),
                        "rules": int(row.get("rules", 1)),
                    }
                    for label, row in dict(seen.get("routes", {})).items()
                },
                "teams": [
                    {"id": int(row["id"]), "name": str(row.get("name", ""))}
                    for row in seen.get("teams", [])
                ],
                "agents": [
                    {"id": int(row["id"]), "name": str(row.get("name", ""))}
                    for row in seen.get("agents", [])
                ],
                "automation_path": str(seen.get("automation_path", "")),
            }
        except StepFailed as failed:
            empty["problem"] = failed.reason
            return empty
        except (AttributeError, KeyError, TypeError, ValueError):
            empty["problem"] = "The host's step broker answered with something else."
            return empty

    def add_route(self, label: str, name: str, kind: str | None) -> dict[str, Any]:
        """Make the Chatwoot rule that assigns ``label``'s hand-offs; raises :class:`StepFailed`.

        Nothing is kept here: the rule is Chatwoot's, and the next read shows it.
        """
        if self._host_steps is None:
            raise StepFailed(
                "This host runs no step broker, so the rule is made on Chatwoot's Automation page."
            )
        step = Step(
            "route_rule",
            name=name,
            label=label,
            assignee_kind="team" if kind == "team" else "agent" if kind == "agent" else None,
        )
        self._host_steps.run([step])
        return self.routes_view()

    def restore(
        self, number: int, *, base: int, author: str, note: str
    ) -> tuple[SettingsVersion, CheckReport, bool]:
        """Publish an earlier version's settings and golden cases again as a new version."""
        old = self._versions.get(number)
        if old is None:
            raise PublishRefused(404, "There is no such version")
        return self.save(
            old.mapping,
            base=base,
            author=author,
            note=note or f"restored version {number}",
            source="restore",
            golden_cases=old.golden,
        )


def stamp_suggestions(
    mapping: Mapping[str, Any],
    *,
    live: ClientConfig,
    confirmed: bool,
    by: str,
    at: str,
) -> dict[str, Any]:
    """The draft with its suggestions confirmation set by the service, never by the page.

    Turning on from off records ``by`` and ``at`` when the administrator ticked ``confirmed``
    and nothing otherwise; staying on keeps the running version's record; off clears it. A
    confirmation written into the draft by a client is overwritten, so a record names who
    really ticked.
    """
    table = mapping.get("suggestions")
    if not isinstance(table, Mapping):
        return dict(mapping)
    kept = {k: v for k, v in table.items() if k not in ("confirmed_by", "confirmed_at")}
    if kept.get("enabled") is True:
        if live.suggestions.enabled:
            record = live.suggestions
            if record.confirmed_at:
                kept["confirmed_by"] = record.confirmed_by
                kept["confirmed_at"] = record.confirmed_at
        elif confirmed:
            kept["confirmed_by"], kept["confirmed_at"] = by, at
    return {**mapping, "suggestions": kept}


def _step_refusal(failed: Exception) -> PublishRefused:
    reason = (
        failed.reason
        if isinstance(failed, StepFailed)
        else "the host's step broker answered with something else"
    )
    step = failed.step if isinstance(failed, StepFailed) else ""
    problems = [
        reason,
        "No version was saved. Steps before this one are done and are safe to repeat.",
    ]
    return PublishRefused(
        502,
        "A step in Chatwoot or the secret store failed, so the version was not published",
        {"problems": problems, "step": step},
    )


def _stale(conflict: SettingsConflict) -> PublishRefused:
    return PublishRefused(
        409,
        "Someone published a newer version first",
        {"base": conflict.base, "current": conflict.current, "changed": list(conflict.changed)},
    )
