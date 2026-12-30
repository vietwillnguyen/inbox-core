"""Golden-set test runs kept in the service's database.

A golden-set test takes minutes, longer than a tunnel in front of the service
keeps a request open, so it runs in the background and the console polls for
it. The record is in the database, not the process, because the next poll can
reach another worker; and the table lets one run go at a time for the whole
client, so a retry after a dropped request is told which run is already going
instead of starting another billed one. The result the check gives is kept
with each case's topic, tier and outcome, never a message or a reply.

A publish that lets the assistant answer more is saved only once a run of that
exact draft has passed (:meth:`GoldenRuns.passed`), so a run is also the record
a held publish waits on.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Engine, delete, insert, select, update
from sqlalchemy.exc import IntegrityError

from inbox_core.store import as_naive_utc
from inbox_core.store.sqlalchemy import golden_runs

__all__ = ["KEPT_RUNS", "PASS_COUNTS_FOR", "STALE_AFTER", "GoldenBusy", "GoldenRuns"]

KEPT_RUNS = 20
"""How many finished runs are kept, oldest dropped first."""

STALE_AFTER = timedelta(minutes=30)
"""How long a run may go before it counts as lost, so a crash cannot block tests for ever."""

PASS_COUNTS_FOR = timedelta(hours=1)
"""How long after it started a passed run lets a publish of its draft go live.

A pass proves the draft against the model and knowledge of that hour; a later
publish of the same draft is tested again. It is longer than :data:`STALE_AFTER`,
so every run that passes still counts when it ends.
"""

LOST: Mapping[str, Any] = {
    "name": "golden_set",
    "status": "failed",
    "detail": "The golden-set test did not finish; start it again.",
    "problems": [],
}


class GoldenBusy(Exception):  # noqa: N818 - a refusal, not an error
    """A run is already going; ``run`` is its record."""

    def __init__(self, run: dict[str, Any]) -> None:
        super().__init__("A golden-set test is already running")
        self.run = run


class GoldenRuns:
    """Run records in ``inbox_golden_runs``, each call in its own transaction."""

    def __init__(
        self, engine: Engine, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._engine = engine
        self._clock = clock

    @staticmethod
    def _data(row: Any) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": row.id,
            "status": "running" if row.running else "done",
            "digest": row.digest,
            "started_at": row.created_at.replace(tzinfo=UTC).isoformat(),
        }
        if row.result is not None:
            data["check"] = row.result
        return data

    def start(self, digest: str) -> dict[str, Any]:
        """Record a new running run of the draft with this digest and return it.

        Raises :class:`GoldenBusy` if one goes.
        """
        self._expire_lost()
        run_id = secrets.token_hex(6)
        began = as_naive_utc(self._clock())
        try:
            with self._engine.begin() as connection:
                connection.execute(
                    insert(golden_runs).values(
                        id=run_id,
                        created_at=began,
                        digest=digest,
                        running=1,
                    )
                )
                kept = connection.execute(
                    select(golden_runs.c.id)
                    .where(golden_runs.c.running.is_(None))
                    .order_by(golden_runs.c.created_at.desc())
                    .offset(KEPT_RUNS)
                ).scalars()
                old = list(kept)
                if old:
                    connection.execute(delete(golden_runs).where(golden_runs.c.id.in_(old)))
        except IntegrityError:
            going = self._going()
            if going is None:
                raise
            raise GoldenBusy(going) from None
        return {
            "id": run_id,
            "status": "running",
            "digest": digest,
            "started_at": began.replace(tzinfo=UTC).isoformat(),
        }

    def finish(self, run_id: str, result: Mapping[str, Any]) -> None:
        """Record the result and end the run."""
        with self._engine.begin() as connection:
            connection.execute(
                update(golden_runs)
                .where(golden_runs.c.id == run_id)
                .values(running=None, result=dict(result))
            )

    def get(self, run_id: str) -> dict[str, Any] | None:
        """A run's state and result, or None for an unknown id."""
        self._expire_lost()
        with self._engine.connect() as connection:
            row = connection.execute(select(golden_runs).where(golden_runs.c.id == run_id)).first()
        return self._data(row) if row else None

    def latest(self) -> dict[str, Any] | None:
        """The newest run that has ended, or None when no run has."""
        self._expire_lost()
        with self._engine.connect() as connection:
            row = connection.execute(
                select(golden_runs)
                .where(golden_runs.c.running.is_(None))
                .order_by(golden_runs.c.created_at.desc())
                .limit(1)
            ).first()
        return self._data(row) if row else None

    def passed(self, digest: str) -> bool:
        """Whether a run of this draft passed, started within :data:`PASS_COUNTS_FOR`."""
        self._expire_lost()
        since = as_naive_utc(self._clock() - PASS_COUNTS_FOR)
        with self._engine.connect() as connection:
            results = connection.execute(
                select(golden_runs.c.result).where(
                    golden_runs.c.digest == digest,
                    golden_runs.c.running.is_(None),
                    golden_runs.c.created_at >= since,
                )
            ).scalars()
            return any(
                isinstance(result, Mapping) and result.get("status") == "passed"
                for result in results
            )

    def _going(self) -> dict[str, Any] | None:
        with self._engine.connect() as connection:
            row = connection.execute(select(golden_runs).where(golden_runs.c.running == 1)).first()
        return self._data(row) if row else None

    def _expire_lost(self) -> None:
        cutoff = as_naive_utc(self._clock() - STALE_AFTER)
        with self._engine.begin() as connection:
            connection.execute(
                update(golden_runs)
                .where(golden_runs.c.running == 1, golden_runs.c.created_at < cutoff)
                .values(running=None, result=dict(LOST))
            )
