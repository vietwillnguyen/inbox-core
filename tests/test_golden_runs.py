"""Golden-set test runs in the database: one at a time, readable from any worker.

Intent: the captain chose that the optional golden-set test run in the
background, the check returning a run id at once and the console polling for
the result; a run takes longer than the tunnel in front of the service keeps a
request open, and a retry must not start a second billed run. The captain
then asked that checks grow with risk: a publish that lets the assistant answer
more waits until a golden-set run of that draft passes.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine

from inbox_core.golden_runs import (
    KEPT_RUNS,
    PASS_COUNTS_FOR,
    STALE_AFTER,
    GoldenBusy,
    GoldenRuns,
)
from inbox_core.store.sqlalchemy import create_schema

DIGEST = "a" * 64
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
    started = runs.start(DIGEST)
    run_id = started["id"]
    assert started == {
        "id": run_id,
        "status": "running",
        "digest": DIGEST,
        "started_at": "2026-12-01T09:00:00+00:00",
    }
    assert runs.get(run_id) == started
    runs.finish(run_id, RESULT)
    assert runs.get(run_id) == {**started, "status": "done", "check": RESULT}


def test_an_unknown_run_is_none(runs: GoldenRuns) -> None:
    assert runs.get("nosuchrun") is None


def test_a_second_run_is_refused_while_one_goes_and_names_it(runs: GoldenRuns) -> None:
    first = runs.start(DIGEST)
    other_draft = "b" * 64
    with pytest.raises(GoldenBusy) as busy:
        runs.start(other_draft)
    assert busy.value.run == first
    runs.finish(first["id"], RESULT)
    assert runs.start(other_draft)["id"] != first["id"]


def test_another_worker_on_the_same_database_sees_the_run_and_the_guard(
    runs: GoldenRuns, clock: Clock
) -> None:
    other = GoldenRuns(runs._engine, clock=clock)
    started = runs.start(DIGEST)
    assert other.get(started["id"]) == started
    with pytest.raises(GoldenBusy):
        other.start(DIGEST)


def test_a_run_that_never_finishes_is_lost_after_a_while_and_no_longer_blocks(
    runs: GoldenRuns, clock: Clock
) -> None:
    lost = runs.start(DIGEST)["id"]
    clock.now += STALE_AFTER + timedelta(seconds=1)
    gone = runs.get(lost)
    assert gone is not None
    assert gone["status"] == "done"
    assert gone["check"]["status"] == "failed"
    assert runs.start(DIGEST)["id"] != lost


def test_only_the_newest_finished_runs_are_kept(runs: GoldenRuns, clock: Clock) -> None:
    ids = []
    for _ in range(KEPT_RUNS + 3):
        run_id = runs.start(DIGEST)["id"]
        runs.finish(run_id, RESULT)
        ids.append(run_id)
        clock.now += timedelta(minutes=1)
    runs.start(DIGEST)
    assert runs.get(ids[0]) is None
    assert runs.get(ids[-1]) is not None


def test_a_finished_pass_counts_for_its_own_draft_and_only_for_a_while(
    runs: GoldenRuns, clock: Clock
) -> None:
    run_id = runs.start(DIGEST)["id"]
    assert not runs.passed(DIGEST)
    runs.finish(run_id, RESULT)
    assert runs.passed(DIGEST)
    assert not runs.passed("b" * 64)
    clock.now += PASS_COUNTS_FOR + timedelta(seconds=1)
    assert not runs.passed(DIGEST)


def test_a_failed_or_lost_run_never_counts_as_a_pass(runs: GoldenRuns, clock: Clock) -> None:
    failed = runs.start(DIGEST)["id"]
    runs.finish(failed, {**RESULT, "status": "failed"})
    assert not runs.passed(DIGEST)
    runs.start(DIGEST)
    clock.now += STALE_AFTER + timedelta(seconds=1)
    assert not runs.passed(DIGEST)


def test_the_newest_finished_run_is_kept_for_the_page_to_read_again(
    runs: GoldenRuns, clock: Clock
) -> None:
    """Intent: the last run's count and time survive a reload because the service keeps them."""
    assert runs.latest() is None
    first = runs.start(DIGEST)
    assert runs.latest() is None
    runs.finish(first["id"], RESULT)
    clock.now += timedelta(minutes=5)
    second = runs.start("b" * 64)
    runs.finish(second["id"], {**RESULT, "status": "failed"})
    clock.now += timedelta(minutes=5)
    running = runs.start("c" * 64)
    latest = runs.latest()
    assert latest is not None
    assert (latest["id"], latest["digest"]) == (second["id"], "b" * 64)
    assert latest["check"]["status"] == "failed"
    assert runs.get(running["id"]) is not None
