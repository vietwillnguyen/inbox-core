"""Golden-set test runs in the database: one at a time, readable from any worker.

Intent: the captain chose that the optional golden-set test run in the
background, the check returning a run id at once and the console polling for
the result; a run takes longer than the tunnel in front of the service keeps a
request open, and a retry must not start a second billed run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine

from inbox_core.golden_runs import KEPT_RUNS, STALE_AFTER, GoldenBusy, GoldenRuns
from inbox_core.store.sqlalchemy import create_schema

RESULT = {"name": "golden_set", "status": "passed", "detail": "43 cases.", "problems": []}


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def runs(tmp_path: object, clock: Clock) -> Iterator[GoldenRuns]:
    engine = create_engine(f"sqlite:///{tmp_path}/golden.db")
    create_schema(engine)
    yield GoldenRuns(engine, clock=clock)
    engine.dispose()


def test_a_run_is_running_until_it_finishes_and_then_holds_its_result(runs: GoldenRuns) -> None:
    run_id = runs.start()
    assert runs.get(run_id) == {"id": run_id, "status": "running"}
    runs.finish(run_id, RESULT)
    assert runs.get(run_id) == {"id": run_id, "status": "done", "check": RESULT}


def test_an_unknown_run_is_none(runs: GoldenRuns) -> None:
    assert runs.get("nosuchrun") is None


def test_a_second_run_is_refused_while_one_goes_and_names_it(runs: GoldenRuns) -> None:
    first = runs.start()
    with pytest.raises(GoldenBusy) as busy:
        runs.start()
    assert busy.value.run == {"id": first, "status": "running"}
    runs.finish(first, RESULT)
    assert runs.start() != first


def test_another_worker_on_the_same_database_sees_the_run_and_the_guard(
    runs: GoldenRuns, clock: Clock
) -> None:
    other = GoldenRuns(runs._engine, clock=clock)
    run_id = runs.start()
    assert other.get(run_id) == {"id": run_id, "status": "running"}
    with pytest.raises(GoldenBusy):
        other.start()


def test_a_run_that_never_finishes_is_lost_after_a_while_and_no_longer_blocks(
    runs: GoldenRuns, clock: Clock
) -> None:
    lost = runs.start()
    clock.now += STALE_AFTER + timedelta(seconds=1)
    gone = runs.get(lost)
    assert gone is not None
    assert gone["status"] == "done"
    assert gone["check"]["status"] == "failed"
    assert runs.start() != lost


def test_only_the_newest_finished_runs_are_kept(runs: GoldenRuns, clock: Clock) -> None:
    ids = []
    for _ in range(KEPT_RUNS + 3):
        run_id = runs.start()
        runs.finish(run_id, RESULT)
        ids.append(run_id)
        clock.now += timedelta(minutes=1)
    runs.start()
    assert runs.get(ids[0]) is None
    assert runs.get(ids[-1]) is not None
