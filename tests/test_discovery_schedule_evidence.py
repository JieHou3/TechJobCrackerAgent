"""Expected schedule slots do not turn missing records into proven outages."""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import httpx

from intent_job_agent.config import DiscoverySchedule
from intent_job_agent.discovery_coverage import _planned_slots, read_coverage
from intent_job_agent.discovery_schedule import run_tick

from . import test_incremental_discovery as samples
from .test_incremental_discovery import BOARD

feed_fixture = samples.feed


def test_elapsed_windows_show_missing_slots_and_no_record_days(feed):
    feed.responses["synthetic"] = httpx.Response(200, json={"jobs": [], "meta": {"total": 0}})
    now = datetime(2026, 12, 11, 17, 0, tzinfo=UTC)
    run_tick(feed.store, [(BOARD, 30, True)], clock=lambda: now, http_client=feed.client)
    evidence = read_coverage(
        feed.store.settings, None, date(2026, 12, 11), as_of=datetime(2026, 12, 11, 18, 0, tzinfo=UTC)
    )["schedule_evidence"]
    assert evidence["observed_days"] == 1
    assert evidence["full_window_days"] == 0
    assert len(evidence["timeline"]) == 7
    assert evidence["timeline"][0]["status"] == "no_record"
    assert evidence["timeline"][-1] == {
        "day": "2026-12-11",
        "planned_slots": 25,
        "elapsed_slots": 5,
        "recorded_elapsed_slots": 1,
        "unrecorded_elapsed_slots": 4,
        "status": "partial",
    }


def test_slots_respect_nonexistent_and_repeated_wall_clock_times():
    zone = ZoneInfo("America/Los_Angeles")
    policy = DiscoverySchedule(start_hour=1, end_hour=3)
    assert len(_planned_slots(date(2027, 3, 14), policy, zone)) == 3
    assert len(_planned_slots(date(2027, 11, 7), policy, zone)) == 7
