"""Synthetic T62–64, no wall-clock dependencies."""

import json
from datetime import UTC, datetime, timedelta

from . import test_incremental_discovery as samples

feed_fixture = samples.feed


def test_actual_commit_time_is_recorded(feed):
    from intent_job_agent.discovery_service import collect_once

    feed.responses["synthetic"] = [samples.posting(1)]

    def clock():
        feed.now += timedelta(seconds=1)
        return feed.now

    report = collect_once(feed.store, [samples.BOARD], clock=clock, http_client=feed.client)
    [source] = report["sources"]
    assert source["fetch_started_at"] < source["last_complete_at"] < source["committed_at"]
    assert json.loads(feed.store.db.execute("SELECT report FROM discovery_source_runs").fetchone()[0]) == source


def test_frozen_due_slots_do_not_credit_catchup(feed):
    from intent_job_agent.discovery_timing import week

    now = datetime(2026, 12, 13, 6, tzinfo=UTC)
    start = "2026-12-06T16:00:00+00:00"
    events = [
        (start, "v1", {"a": "complete", "b": "failed"}),
        ("2026-12-06T16:30:00+00:00", "v1", {"a": "complete", "b": "complete"}),
        ("2026-12-06T17:00:00+00:00", "v2", {"a": "complete"}),
    ]
    result = week(
        now.date() - timedelta(days=1), now, feed.store.settings.discovery.schedule, {"a": 30, "b": 120}, events
    )
    assert result["planned_slots"] == 175 and result["planned_sources"] == 224
    assert result["versions"]["v1"]["complete"] == 2
    assert result["versions"]["v2"]["complete"] == 1
    assert result["versions"]["v1"]["failed"] == 1 and not result["passed"]


def test_exact_and_bounded_deadlines():
    from intent_job_agent.discovery_timing import delay

    start = datetime(2026, 12, 11, 17, 1, tzinfo=UTC)
    at = start + timedelta(minutes=45)
    assert delay(start, at, 45)["status"] == "on_time"
    assert delay(start, at + timedelta(seconds=1), 45)["status"] == "late"
    assert delay(start, at, 45, start - timedelta(seconds=1))["status"] == "uncertain"
    assert delay(start, at + timedelta(days=1), 45)["status"] == "late"
    assert delay(None, at, 45)["status"] == "unknown"


def test_overnight_and_overdue_do_not_inflate_latency(feed):
    from intent_job_agent.discovery_timing import classify

    policy = feed.store.settings.discovery.schedule
    at = datetime(2026, 12, 11, 17, tzinfo=UTC)
    assert classify(at, None, 45, None, at + timedelta(hours=1), policy)["status"] == "overdue_unconfirmed"
    assert classify(at - timedelta(hours=3), at, 45, None, at, policy)["status"] == "overnight"
    assert classify(at, at + timedelta(days=1), 45, None, at + timedelta(days=1), policy)["status"] == "late"
