"""Timing evidence at discovery and after a later source republication."""

from datetime import date, timedelta

from intent_job_agent import discovery_store as ledger
from intent_job_agent.discovery_coverage import read_coverage
from intent_job_agent.domain import Job

from . import test_incremental_discovery as samples
from .test_incremental_discovery import BOARD

feed_fixture = samples.feed


def job(number, attributes):
    return Job(
        id=f"synthetic-{number}",
        source="greenhouse",
        title=f"Synthetic ML role {number}",
        url=f"https://careers.example/jobs/{number}",
        description="Synthetic posting.",
        tags=[],
        attributes=attributes,
    )


def ingest(feed, jobs, now):
    ledger.migrate(feed.store)
    run = ledger.begin_run(feed.store, [BOARD], now)
    ledger.ingest_result(feed.store, run, BOARD, ledger.FetchResult(jobs=jobs), now)
    ledger.finish_run(feed.store, run, now)


def test_latency_uses_original_observation_and_separates_ineligible_times(feed):
    (feed.store.path.parent / "boards.yaml").write_text(
        "boards: [{provider: greenhouse, board: synthetic}]", encoding="utf-8"
    )
    now = feed.now
    ingest(feed, [job(1, {"published_at": "2026-01-05T10:00:00+00:00"})], now)
    second = [
        job(1, {"published_at": "2026-01-05T12:11:00Z"}),
        job(2, {"published_at": "2026-01-05T12:00:00Z"}),
        job(3, {"published_at": "2026-01-05"}),
        job(4, {"published_at": "2026-01-05T12:00:00"}),
        job(5, {"source_posted_label": "Posted Today"}),
        job(6, {"updated_at": "2026-01-05T12:02:00Z"}),
        job(7, {"published_at": "2026-01-05T15:00:00-05:00"}),
        job(8, {}),
    ]
    ingest(feed, second, now + timedelta(minutes=10))
    timing = read_coverage(feed.store.settings, None, date(2026, 1, 5))["publication_to_discovery"]
    assert timing["baseline"]["samples"] == 1
    assert timing["baseline"]["p95_minutes"] == 120
    fresh = timing["new"]
    assert fresh["observed"] == 7 and fresh["samples"] == 1
    assert fresh["median_minutes"] == fresh["p95_minutes"] == 10
    assert fresh["unusable"] == {
        "date_only": 1,
        "no_timezone": 1,
        "relative_label": 1,
        "updated_only": 1,
        "missing": 1,
        "after_first_seen": 1,
    }


def test_publication_is_not_republication(feed):
    from intent_job_agent.discovery_latency import publication

    ingest(feed, [job(1, {})], feed.now)
    now = feed.now + timedelta(minutes=10)
    ingest(feed, [job(1, {}), job(2, {"published_at": "2026-01-05T12:00:00Z"})], now)
    db = feed.store.db
    scope, post = db.execute("select scope,post_id from discovery_events where kind='new'").fetchone()
    proof = publication(db, scope, post, now)
    assert proof["last"] and proof["previous"]
    assert not proof["original"] and not proof["recent"]
    db.execute(
        "update discovery_events set data=json_set(data,'$.original_published_at',?) where kind='new'",
        ("2026-01-05T12:01:00Z",),
    )
    assert publication(db, scope, post, now)["recent"]
    assert not publication(db, scope, post, now + timedelta(hours=5))["recent"]
