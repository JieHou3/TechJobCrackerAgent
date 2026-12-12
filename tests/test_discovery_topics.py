"""Synthetic scheduled topic refreshes."""

import json
from datetime import UTC, datetime, timedelta

import httpx

from . import test_incremental_discovery as samples
from .test_discovery_curated import row

feed_fixture = samples.feed


def test_opt_in_twice_per_day_and_immutable_revisions(feed):
    from intent_job_agent.discovery_topics import refresh

    now = datetime(2026, 12, 11, 16, tzinfo=UTC)
    calls = []

    def handler(req):
        calls.append(req.url.host)
        if req.url.host == "api.github.com":
            return httpx.Response(200, json=[{"sha": "b" * 40}])
        assert req.url.host == "raw.githubusercontent.com" and "b" * 40 in req.url.path
        return httpx.Response(200, content=json.dumps([row()]).encode())

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert refresh(feed.store, client, now) == {}
        s = feed.store.settings
        feed.store.settings = s.model_copy(
            update={"discovery": s.discovery.model_copy(update={"curated_refresh": True})}
        )
        assert refresh(feed.store, client, now - timedelta(minutes=1)) == {}
        assert set(refresh(feed.store, client, now).values()) == {"imported"}
        assert refresh(feed.store, client, now + timedelta(minutes=30)) == {}
        assert set(refresh(feed.store, client, now + timedelta(hours=6)).values()) == {"unchanged"}
    assert calls.count("api.github.com") == 4 and calls.count("raw.githubusercontent.com") == 2
    assert feed.count("discovery_curated_snapshots") == 2


def test_bad_shape_pauses_later_window(feed):
    from intent_job_agent.discovery_topics import refresh

    s = feed.store.settings
    feed.store.settings = s.model_copy(update={"discovery": s.discovery.model_copy(update={"curated_refresh": True})})
    now = datetime(2026, 12, 11, 16, tzinfo=UTC)

    def handler(req):
        return httpx.Response(
            200, json=[{"sha": "a" * 40}] if req.url.host == "api.github.com" else [{"unexpected": True}]
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert "schema_paused" in refresh(feed.store, client, now).values()
        assert "schema_paused" in refresh(feed.store, client, now + timedelta(days=1)).values()
    assert feed.count("jobs") == 0


def test_isolated_bad_url_is_not_global_schema_drift(feed):
    from intent_job_agent.discovery_topics import refresh

    s = feed.store.settings
    feed.store.settings = s.model_copy(update={"discovery": s.discovery.model_copy(update={"curated_refresh": True})})
    now = datetime(2026, 12, 11, 16, tzinfo=UTC)

    def handler(req):
        listings = [row(url=f"https://jobs.example.org/{i}") for i in range(100)] + [row(url="invalid")]
        return httpx.Response(200, json=[{"sha": "b" * 40}] if req.url.host == "api.github.com" else listings)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert set(refresh(feed.store, client, now).values()) == {"imported"}
    assert feed.count("discovery_curated_observations") == 200
