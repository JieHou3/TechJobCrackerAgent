"""Synthetic official feeds and an isolated SQLite database for Phase 1."""

from contextlib import closing
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from intent_job_agent import discovery_store as ledger
from intent_job_agent.boards import BoardSpec
from intent_job_agent.config import Settings
from intent_job_agent.discovery import stable_job_id
from intent_job_agent.discovery_service import collect_once
from intent_job_agent.domain import Job
from intent_job_agent.store import Store

BOARD = BoardSpec(provider="greenhouse", board="synthetic")
SECOND = BoardSpec(provider="greenhouse", board="synthetic-second")


def posting(number, *, text="<p>Build models</p>", url=None, title="ML Engineer", req=None):
    return {
        "id": number,
        "title": title,
        "location": {"name": "Seattle, WA"},
        "content": text,
        "absolute_url": url or f"https://careers.example/jobs/{number}",
        "requisition_id": req,
        "updated_at": "2026-01-05T10:00:00Z",
    }


class Feed:
    def __init__(self, store, client):
        self.store = store
        self.client = client
        self.now = datetime(2026, 1, 5, 12, tzinfo=UTC)
        self.responses = {}
        self.requests = []

    def get(self, request):
        self.requests.append(request)
        value = self.responses[request.url.path.split("/")[-2]]
        if isinstance(value, httpx.Response):
            return value
        return httpx.Response(200, json={"jobs": value, "meta": {"total": len(value)}})

    def run(self, *sources, **responses):
        self.responses.update(responses)
        result = collect_once(self.store, sources or (BOARD,), clock=lambda: self.now, http_client=self.client)
        self.now += timedelta(minutes=1)
        return result

    def count(self, table):
        return self.store.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


@pytest.fixture(name="feed")
def feed(tmp_path):
    settings = Settings.load("configs/default.yaml")
    storage = settings.storage.model_copy(update={"data_dir": str(tmp_path), "db_path": str(tmp_path / "agent.sqlite")})
    settings = settings.model_copy(update={"storage": storage})
    store = Store(storage.db_path, settings)
    with closing(store.db), httpx.Client(transport=httpx.MockTransport(lambda request: out.get(request))) as client:
        out = Feed(store, client)
        yield out


def kinds(report):
    return [event["kind"] for event in report["events"]]


def test_baseline_repeat_two_new_and_one_changed(feed):
    first = [posting(i) for i in range(1, 101)]
    report = feed.run(synthetic=first)
    assert report["status"] == "success"
    assert kinds(report) == ["baseline"] * 100
    assert kinds(feed.run()) == []
    assert feed.count("analysis_queue") == 100
    changed = posting(1, text="Build models. Visa sponsorship is available.")
    report = feed.run(synthetic=[changed, *first[1:], posting(101), posting(102)])
    assert kinds(report) == ["changed", "new", "new"]
    assert report["events"][0]["url"] == changed["absolute_url"]
    assert len(feed.store.jobs()) == 102
    job = feed.store.job(stable_job_id("greenhouse", "synthetic:1"))
    assert job.description == "Build models"
    assert feed.count("job_versions") == 103


def test_format_tracking_and_timestamp_churn_are_not_changes(feed):
    feed.run(synthetic=[posting(1)])
    edited = posting(
        1, text="<div><strong>Build</strong>   models</div>", url="https://careers.example/jobs/1?utm_source=board"
    )
    edited["updated_at"] = "2026-01-06T01:00:00Z"
    assert kinds(feed.run(synthetic=[edited])) == []
    assert feed.count("analysis_queue") == 1
    assert feed.count("job_versions") == 1


def test_missing_detail_stays_pending_and_preserves_full_description(feed):
    feed.run(synthetic=[posting(1), posting(2, text="")])
    assert feed.count("analysis_queue") == 1
    report = feed.run(synthetic=[posting(1, text=""), posting(2, text="Train models")])
    assert kinds(report) == ["detail_pending", "changed"]
    assert feed.count("analysis_queue") == 2
    assert feed.store.job(stable_job_id("greenhouse", "synthetic:1")).description == "Build models"


def test_lifecycle_only_after_complete_same_scope_and_grace(feed):
    feed.run(synthetic=[posting(1)])
    job = feed.store.jobs()[0]
    narrow = BOARD.model_copy(update={"title_include": ("Data",)})
    assert kinds(feed.run(narrow)) == []
    assert kinds(feed.run(synthetic=[])) == ["missing"]
    assert feed.store.is_open(job)
    assert kinds(feed.run()) == []
    feed.now += timedelta(minutes=30)
    error = httpx.Response(200, json={"jobs": [], "meta": {"total": 12}})
    report = feed.run(synthetic=error)
    assert report["status"] == "failed"
    assert feed.store.is_open(job)
    assert kinds(feed.run(synthetic=[])) == ["closed"]
    assert not feed.store.is_open(job)
    assert kinds(feed.run(synthetic=[posting(1)])) == ["reopened"]
    assert feed.store.is_open(job)


def test_rate_limit_does_not_block_other_source_or_overwrite_watermark(feed):
    first = feed.run(BOARD, SECOND, synthetic=[posting(1)], **{"synthetic-second": []})
    complete = first["sources"][0]["last_complete_at"]
    report = feed.run(
        BOARD,
        SECOND,
        synthetic=httpx.Response(429, headers={"Retry-After": "1800"}),
        **{"synthetic-second": [posting(2)]},
    )
    assert report["status"] == "partial"
    assert kinds(report) == ["new"]
    limited = report["sources"][0]
    assert limited["error"] == "rate_limit"
    assert limited["retry_at"] is not None
    assert limited["last_complete_at"] == complete
    count = len(feed.requests)
    assert feed.run()["sources"][0]["error"] == "paused"
    assert len(feed.requests) == count


def test_cross_source_link_reuses_legacy_id_and_keeps_unknown_query_keys(feed):
    old = Job(
        id="historical",
        title="ML Engineer",
        company="Synthetic",
        tags=[],
        url="https://careers.example/jobs/1?job=alpha",
        description="Reviewed",
    )
    feed.store.add_job(old)
    feed.store.list_applications([old.id], "2026-01-05")
    feed.store.set_application_status([old.id], "applied", by_user=True)
    report = feed.run(
        BOARD,
        SECOND,
        synthetic=[posting(1, url=f"{old.url}&gh_src=x")],
        **{"synthetic-second": [posting(2, url=old.url), posting(3, url=old.url.replace("alpha", "beta"))]},
    )
    assert kinds(report) == ["new_source", "baseline", "baseline"]
    assert report["events"][0]["job_id"] == old.id
    assert report["events"][1]["job_id"] != old.id
    assert old.id in report["events"][1]["possible_duplicates"]
    assert feed.store.job(old.id) == old
    assert feed.store.applications()[old.id]["status"] == "applied"
    assert len(feed.store.jobs()) == 3
    assert feed.count("analysis_queue") == 2
    feed.run(BOARD, SECOND, synthetic=[], **{"synthetic-second": [posting(2, url=old.url)]})
    feed.now += timedelta(minutes=31)
    feed.run(BOARD, SECOND)
    assert not feed.store.is_open(old)
    assert feed.store.is_open(feed.store.job(report["events"][1]["job_id"]))


def test_company_scoped_req_suggests_group_without_collapsing_postings(feed):
    other = SECOND.model_copy(update={"company": "Synthetic"})
    board = BOARD.model_copy(update={"company": "Synthetic"})
    report = feed.run(
        board,
        other,
        synthetic=[posting(1, req="RQ1"), posting(2, req="RQ2")],
        **{"synthetic-second": [posting(3, req="RQ1"), posting(4, req="RQ3")]},
    )
    assert kinds(report) == ["baseline"] * 4
    assert len(feed.store.jobs()) == 4
    assert report["events"][0]["job_id"] in report["events"][2]["possible_duplicates"]


def test_migration_rollback_and_retry(feed, monkeypatch):
    old = Job(id="existing", title="Reviewed", tags=[])
    feed.store.add_job(old)
    old_schema = ledger.SCHEMA
    monkeypatch.setattr(ledger, "SCHEMA", (*old_schema[:-1], "malformed sql"))
    with pytest.raises(ledger.sqlite3.OperationalError):
        ledger.migrate(feed.store)
    assert not ledger.installed(feed.store.db)
    assert feed.store.job(old.id) == old
    monkeypatch.setattr(ledger, "SCHEMA", old_schema)
    ledger.migrate(feed.store)
    ledger.migrate(feed.store)
    assert ledger.installed(feed.store.db)
    assert (feed.store.path.parent / "agent.sqlite.pre-discovery-v1.bak").exists()


def test_ingestion_rollback_and_replay(feed, monkeypatch):
    ledger.migrate(feed.store)
    run = ledger.begin_run(feed.store, [BOARD], feed.now)
    job = Job(
        id="incoming",
        source="greenhouse",
        board=BOARD.board,
        title="New",
        url="https://careers.example/job/incoming",
        tags=[],
        description="Build models",
    )
    result = ledger.FetchResult(jobs=[job])
    original = ledger.record_event

    def fail_after_event(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("synthetic crash")

    monkeypatch.setattr(ledger, "record_event", fail_after_event)
    with pytest.raises(RuntimeError, match="synthetic crash"):
        ledger.ingest_result(feed.store, run, BOARD, result, feed.now)
    assert feed.store.jobs() == []
    assert feed.count("job_versions") == feed.count("discovery_events") == feed.count("analysis_queue") == 0
    assert ledger.discovery_status(feed.store.db)["status"] == "running"
    monkeypatch.setattr(ledger, "record_event", original)
    ledger.ingest_result(feed.store, run, BOARD, result, feed.now)
    ledger.ingest_result(feed.store, run, BOARD, result, feed.now)
    ledger.finish_run(feed.store, run, feed.now)
    assert kinds(ledger.discovery_status(feed.store.db)) == ["baseline"]
    assert feed.count("job_versions") == feed.count("discovery_events") == feed.count("analysis_queue") == 1


def test_one_sweep_sees_legacy_writes_from_another_connection(feed):
    legacy_url = "https://careers.example/jobs/900"
    clock = feed.now
    calls = []

    def synthesize(request):
        board = request.url.path.split("/")[-2]
        if board == "synthetic-second":
            other = Store(feed.store.path, feed.store.settings)
            with closing(other.db):
                other.add_job(Job(id="legacy-concurrent", title="ML Engineer", url=legacy_url, tags=[]))
        calls.append(board)
        jobs = [posting(900, url=legacy_url)] if board == "synthetic-second" else [posting(1)]
        return httpx.Response(200, json={"jobs": jobs, "meta": {"total": len(jobs)}})

    with httpx.Client(transport=httpx.MockTransport(synthesize)) as client:
        assert collect_once(feed.store, [BOARD, SECOND], clock=lambda: clock, http_client=client)["status"] == "success"
    assert calls == ["synthetic", "synthetic-second"]
    assert feed.store.db.execute("SELECT job_id FROM job_observations WHERE url=?", (legacy_url,)).fetchone()[0] == (
        "legacy-concurrent"
    )


def test_shared_number_does_not_swallow_new_intern(feed):
    director = posting(1, title="Sales Director", req="REQ-100")
    intern = posting(2, title="ML Intern", req="REQ-100")
    feed.run(synthetic=[director])
    report = feed.run(synthetic=[director, intern])
    assert kinds(report) == ["new"]
    assert feed.store.job(report["events"][0]["job_id"]).title == "ML Intern"
    assert feed.count("analysis_queue") == 2
    assert not kinds(feed.run(synthetic=[intern, director]))


def test_shared_official_url_is_ambiguous(feed):
    from intent_job_agent.discovery_leads import _official_ids

    url = "https://careers.example/jobs/42"
    feed.run(synthetic=[posting(i, url=url, req="R") for i in range(2)])
    assert len(_official_ids(feed.store.db)[url]) == 2
    assert feed.count("analysis_queue") == 2


def test_same_post_across_filters_distinct_tenants(feed):
    first = feed.run(synthetic=[posting(1)])
    narrow = BOARD.model_copy(update={"title_include": ("ML",)})
    feed.run(narrow, SECOND, **{"synthetic-second": [posting(1)]})
    assert feed.count("job_observations") == 3
    assert len(feed.store.jobs()) == 2
    assert feed.count("analysis_queue") == 2
    assert feed.store.is_open(feed.store.job(first["events"][0]["job_id"]))


@pytest.mark.parametrize("count,req", [(731, "batch"), (37, "XR-773")])
def test_dense_number_collision_and_reverse_replay(feed, count, req):
    rows = [posting(i, req=req, title=f"Team {i}") for i in range(count)]
    report = feed.run(synthetic=rows)
    assert len({e["job_id"] for e in report["events"]}) == count
    assert all(len(e["possible_duplicates"]) <= 5 for e in report["events"])
    assert not kinds(feed.run(synthetic=rows[::-1]))
    assert feed.count("analysis_queue") == count


def test_shared_link_does_not_claim_unbound_legacy_application(feed):
    url = "https://careers.example/jobs/999"
    old = Job(id="historical", title="ML Engineer", tags=[], url=url)
    feed.store.add_job(old)
    feed.store.list_applications([old.id], "2026-01-05")
    feed.store.set_application_status([old.id], "applied", by_user=True)
    feed.run(synthetic=[posting(2, url=url), posting(1, url=url)])
    assert feed.count("jobs") == 3
    assert feed.count("analysis_queue") == 2
    assert feed.store.applications()[old.id]["status"] == "applied"


def test_history_collision_is_reported_without_rewriting_observations(feed):
    feed.run(synthetic=[posting(1), posting(2)])
    db = feed.store.db
    with db:
        db.execute("UPDATE job_observations SET job_id=(SELECT min(job_id) FROM job_observations)")
    report = feed.run()
    assert report["sources"][0]["identity_repair_required"] == 1
    assert db.execute("SELECT count(DISTINCT job_id) FROM job_observations").fetchone()[0] == 1
