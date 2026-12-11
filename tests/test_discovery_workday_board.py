"""Synthetic Workday public pages. All requests use MockTransport."""

from datetime import timedelta

import httpx
import pytest

from intent_job_agent.boards import BoardSpec
from intent_job_agent.discovery_service import collect_once
from intent_job_agent.domain import Job
from intent_job_agent.workday_board import Board

from . import test_incremental_discovery as samples
from .test_incremental_discovery import kinds

feed_fixture = samples.feed
URL = "https://synthetic.wd1.myworkdayjobs.com/External"


def card(n):
    return {
        "externalPath": f"/job/Seattle/ML-Engineer_JR{n}",
        "title": "Synthetic ML Engineer",
        "locationsText": "2 Locations",
        "postedOn": "Posted 2 Days Ago",
    }


@pytest.mark.parametrize(
    "rejected",
    [
        "https://synthetic.wd1.myworkdayjobs.com.evil.example/External",
        "https://127.0.0.1/External",
        "https://synthetic.wd1.myworkdayjobs.com/External/job/Engineer",
        "https://name:password@synthetic.wd1.myworkdayjobs.com/External",
    ],
)
def test_careers_url_is_restricted_to_known_workday_origin_and_site(rejected):
    with pytest.raises(ValueError):
        Board.parse(rejected)


def test_english_locale_and_default_board_have_same_identity():
    assert Board.parse(URL) == Board.parse(URL.replace("/External", "/en-US/External"))


def test_workday_locale_alias_preserves_an_existing_legacy_job(feed):
    spec = BoardSpec(provider="workday", board=URL)
    path = card(1)["externalPath"]
    legacy = Job(id="legacy", source="workday", tags=[], url=URL.replace("/External", "/en-US/External") + path)
    feed.store.add_job(legacy)

    def handler(request):
        if request.method == "POST":
            return httpx.Response(200, json={"total": 1, "jobPostings": [card(1)]})
        return httpx.Response(200, json={"jobPostingInfo": {"jobDescription": "SYNTHETIC"}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = collect_once(feed.store, [spec], clock=lambda: feed.now, http_client=client)
    assert kinds(result) == ["new_source"]
    assert result["events"][0]["job_id"] == legacy.id
    assert feed.store.jobs() == [legacy]


def test_full_pagination_and_detail_rotates_and_keeps_all_locations(feed):
    spec = BoardSpec(provider="workday", board=URL, company="Synthetic")
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.method == "POST":
            import json

            page = json.loads(request.content)
            assert page["searchText"] == "" and page["appliedFacets"] == {}
            offset = page["offset"]
            return httpx.Response(
                200, json={"total": 21, "jobPostings": [card(n) for n in range(offset, min(21, offset + 20))]}
            )
        jid = request.url.path.rsplit("_", 1)[-1]
        return httpx.Response(
            200,
            json={
                "jobPostingInfo": {
                    "jobDescription": "<p>SYNTHETIC Workday job</p>",
                    "location": "US, WA, Seattle",
                    "additionalLocations": ["US, CA, Remote", "Canada, Remote"],
                    "jobReqId": jid,
                }
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:

        def run():
            report = collect_once(feed.store, [spec], clock=lambda: feed.now, http_client=client)
            feed.now += timedelta(minutes=30)
            return report

        first = run()
        assert first["status"] == "success"
        assert first["sources"][0]["pages"] == 2
        assert first["sources"][0]["received"] == 21
        assert first["sources"][0]["detail_pending"] == 11
        assert len([req for req in calls if req[0] == "GET"]) == 10
        event = next(e for e in first["events"] if not e["detail_pending"])
        assert event["location"] == "US, WA, Seattle; US, CA, Remote; Canada, Remote"
        assert event["original_published_at"] is None
        assert event["url"].startswith(URL + "/job/")
        assert run()["sources"][0]["detail_pending"] == 1
        assert run()["sources"][0]["detail_pending"] == 0
        assert not kinds(run())


@pytest.mark.parametrize("invalid", ["empty", "loop", "blocked", "unsafe_path", "oversize"])
def test_partial_or_unsafe_listing_cannot_advance_watermark_or_close(feed, invalid):
    spec = BoardSpec(provider="workday", board=URL)
    good = True
    calls = []

    def handler(request):
        import json

        calls.append(str(request.url))
        if request.method == "GET":
            return httpx.Response(200, json={"jobPostingInfo": {"jobDescription": "Synthetic"}})
        offset = json.loads(request.content)["offset"]
        if good:
            return httpx.Response(200, json={"total": 1, "jobPostings": [card(40)]})
        if offset == 0:
            return httpx.Response(200, json={"total": 21, "jobPostings": [card(n) for n in range(20)]})
        if invalid == "oversize":
            return httpx.Response(200, content=b"x" * (9 * 1024 * 1024))
        if invalid == "blocked":
            return httpx.Response(429, headers={"Retry-After": "1800"})
        if invalid == "loop":
            postings = [card(0)]
        elif invalid == "unsafe_path":
            postings = [card(21) | {"externalPath": "/job/%2e%2e/%2f/invalid"}]
        else:
            postings = []
        return httpx.Response(200, json={"total": 21, "jobPostings": postings})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        first = collect_once(feed.store, [spec], clock=lambda: feed.now, http_client=client)
        good = False
        for minutes in (30, 75):
            result = collect_once(
                feed.store,
                [spec],
                clock=lambda minutes=minutes: feed.now + timedelta(minutes=minutes),
                http_client=client,
            )
            summary = result["sources"][0]
            assert summary["status"] == "incomplete"
            if invalid == "blocked":
                assert summary["retry_at"] is not None
            assert summary["last_complete_at"] == first["sources"][0]["last_complete_at"]
            assert result["events"] == []
            assert len(feed.store.jobs()) == 1 and feed.store.is_open(feed.store.jobs()[0])
        assert all(url.startswith("https://synthetic.wd1.myworkdayjobs.com/wday/cxs/") for url in calls)
