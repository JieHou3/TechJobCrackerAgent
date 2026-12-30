"""Synthetic schedule tests. No real tasks, hosted models, or network."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from intent_job_agent.discovery_lock import collection_lock
from intent_job_agent.discovery_schedule import business_slot, run_tick
from intent_job_agent.domain import InvariantError

from . import test_incremental_discovery as samples
from .test_incremental_discovery import BOARD, SECOND, posting

feed_fixture = samples.feed


@pytest.mark.parametrize(
    ("when", "hour", "minute"),
    [
        ("2026-12-11T15:59:00+00:00", None, None),
        ("2026-12-11T16:00:00+00:00", 16, 0),
        ("2026-12-11T17:48:11+00:00", 17, 30),
        ("2026-12-12T04:00:42+00:00", 4, 0),
        ("2026-12-12T04:01:00+00:00", None, None),
        ("2027-03-14T15:00:00+00:00", 15, 0),
        ("2027-11-07T16:00:00+00:00", 16, 0),
    ],
)
def test_pacific_window_and_daylight_saving(when, hour, minute, feed):
    instant = datetime.fromisoformat(when)
    actual = business_slot(instant, feed.store.settings.discovery.schedule)
    assert actual == (None if hour is None else instant.replace(hour=hour, minute=minute, second=0))


def test_tick_audits_missed_slots_and_skips_repeated_runs(feed):
    feed.now = datetime(2026, 12, 11, 16, tzinfo=UTC)
    feed.responses["synthetic"] = [posting(1)]
    args = (feed.store, [(BOARD, 30, True)])
    call = dict(clock=lambda: feed.now, http_client=feed.client)
    assert run_tick(*args, **call)["status"] == "success"
    assert run_tick(*args, **call)["status"] == "duplicate_slot"
    feed.now += timedelta(hours=2, minutes=15)
    report = run_tick(*args, **call)
    assert report["missed_slots"] == 3
    assert report["status"] == "success"
    assert len(feed.requests) == 2


def test_manual_and_scheduled_passes_share_nonblocking_lock(feed):
    feed.now = datetime(2026, 12, 11, 16, tzinfo=UTC)
    with collection_lock(feed.store.path) as acquired:
        assert acquired
        assert (
            run_tick(feed.store, [(BOARD, 30, True)], clock=lambda: feed.now, http_client=feed.client)["status"]
            == "busy"
        )
        with pytest.raises(InvariantError, match="already running"):
            feed.run(synthetic=[posting(1)])
    assert feed.requests == []
    feed.run(synthetic=[posting(1)])
    report = run_tick(feed.store, [(BOARD, 30, True)], clock=lambda: feed.now, http_client=feed.client)
    assert report["status"] == "not_due"
    assert len(feed.requests) == 1


def test_per_source_intervals_and_budget_deferral(feed):
    feed.now = datetime(2026, 12, 11, 16, tzinfo=UTC)
    feed.responses.update(synthetic=[posting(1)], **{"synthetic-second": [posting(2)]})
    sources = [(SECOND, 120, False), (BOARD, 30, True)]
    # Simulate expiry after the first source's last allowed request.
    times = iter([0, 0])
    first = run_tick(
        feed.store, sources, clock=lambda: feed.now, http_client=feed.client, monotonic=lambda: next(times, 1200)
    )
    assert first["status"] == "partial" and first["deferred"] == 1
    assert len(feed.requests) == 1 and "/synthetic/" in feed.requests[0].url.path
    feed.now += timedelta(minutes=30)
    second = run_tick(feed.store, sources, clock=lambda: feed.now, http_client=feed.client, wait=lambda _: None)
    assert second["status"] == "success"
    assert "/synthetic-second/" in feed.requests[1].url.path
    feed.now += timedelta(minutes=30)
    assert run_tick(feed.store, sources, clock=lambda: feed.now, http_client=feed.client)["due"] == 1


def test_restart_respects_retry_after(feed):
    feed.now = datetime(2026, 12, 11, 16, tzinfo=UTC)
    feed.responses["synthetic"] = httpx.Response(429, headers={"Retry-After": "3600"})
    args = (feed.store, [(BOARD, 30, True)])
    call = dict(clock=lambda: feed.now, http_client=feed.client)
    assert run_tick(*args, **call)["status"] == "failed"
    feed.now += timedelta(minutes=30)
    assert run_tick(*args, **call)["status"] == "not_due"
    assert len(feed.requests) == 1
    feed.now += timedelta(minutes=30)
    feed.responses["synthetic"] = [posting(1)]
    assert run_tick(*args, **call)["status"] == "success"
    assert len(feed.requests) == 2


def test_outside_window_does_not_migrate_or_request(feed):
    feed.now = datetime(2026, 12, 11, 15, 59, tzinfo=UTC)
    assert run_tick(feed.store, [(BOARD, 30, True)], clock=lambda: feed.now, http_client=feed.client) == {
        "status": "outside_window"
    }
    assert feed.requests == []
    assert not feed.store.db.execute("SELECT 1 FROM sqlite_master WHERE name='discovery_ticks'").fetchone()


def test_catchup_does_not_shift_regular_schedule_and_priority_is_first(feed):
    feed.now = datetime(2026, 12, 11, 17, 30, tzinfo=UTC)
    feed.responses.update(synthetic=[posting(1)], **{"synthetic-second": [posting(2)]})
    sources = [(SECOND, 120, False), (BOARD, 30, True)]

    def tick():
        return run_tick(feed.store, sources, clock=lambda: feed.now, http_client=feed.client, wait=lambda _: None)

    assert tick()["due"] == 2
    feed.now += timedelta(minutes=30)
    result = tick()
    assert result["due"] == 2
    assert "/synthetic/" in feed.requests[2].url.path
    assert result["due_high"] == 1 and result["due_regular"] == 1
    feed.now += timedelta(minutes=30)
    assert tick()["due"] == 1


def test_priority_plan_reports_unknown_and_overload(feed):
    from intent_job_agent.discovery_schedule import capacity

    policy = feed.store.settings.discovery.schedule
    boards = [(BOARD, 30, True), (SECOND, 120, False)]
    assert capacity(boards, policy, {})["status"] == "unmeasured"
    cost = {samples.ledger.scope_key(BOARD): 601, samples.ledger.scope_key(SECOND): 30}
    assert capacity(boards, policy, cost)["status"] == "over_budget"


@pytest.mark.parametrize("minutes", [0, 30, None])
@pytest.mark.parametrize("committed", [0, 1, 2])
def test_recover_scheduled_attempt(feed, monkeypatch, minutes, committed):
    from intent_job_agent import discovery_store as ledger
    from intent_job_agent.discovery_timing import evidence

    feed.now = datetime(2026, 12, 11, 16, tzinfo=UTC)
    start = ledger.stamp(feed.now)
    feed.responses.update(synthetic=[posting(1)], **{"synthetic-second": [posting(2)]})
    sources = [(BOARD, 30, True), (SECOND, 120, False)]
    runtime = dict(expected="v", fingerprint="v")
    db = feed.store.db

    def tick():
        return run_tick(
            feed.store, sources, clock=lambda: feed.now, http_client=feed.client, runtime=runtime, wait=lambda _: None
        )

    original = ledger.ingest_result

    def crash(*args, **kwargs):
        if not committed:
            raise KeyboardInterrupt
        result = original(*args, **kwargs)
        if db.execute("select count(*) from discovery_source_runs where status='complete'").fetchone()[0] == committed:
            raise KeyboardInterrupt
        return result

    with monkeypatch.context() as m:
        m.setattr(ledger, "ingest_result", crash)
        with pytest.raises(KeyboardInterrupt):
            tick()

    def events():
        return list(map(tuple, db.execute("select * from discovery_events where run_id=1")))

    before = events()
    if minutes is None:
        runtime.update(expected="changed", fingerprint="changed")
    feed.now += timedelta(minutes=minutes or 0)
    with collection_lock(feed.store.path):
        assert tick()["status"] == "busy"
    assert ledger.discovery_status(db, 1)["status"] == "running"
    assert tick()["status"] in {"success", "not_due"}
    assert tick()["status"] == "duplicate_slot"
    assert db.execute("select count(*) from discovery_tick_interruptions").fetchone()[0] == 1
    run = ledger.discovery_status(db, 1)
    assert run["finished_at"] and events() == before
    assert [x["status"] for x in run["sources"]] == ["complete"] * committed + ["interrupted"] * (2 - committed)
    intervals = {ledger.scope_key(b): i for b, i, _ in sources}
    rows = evidence(db, start, ledger.stamp(feed.now + timedelta(minutes=1)), intervals)
    assert len(rows) == 1 + bool(minutes)
    if minutes is None:
        assert rows[0][1] == "unknown"
        return
    assert rows[0][1] == "v"
    assert list(rows[0][2].values()).count("complete") == (committed if minutes else 2)
