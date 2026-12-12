"""Synthetic employer contracts. No network or live credentials."""

import json

import pytest
import yaml

from intent_job_agent.domain import InvariantError

from . import test_incremental_discovery as samples
from .test_discovery_workday_board import URL, card
from .test_source_catalog import source

feed_fixture = samples.feed


def check(feed, provider, payload):
    from intent_job_agent.discovery_contract import check_contract

    root = feed.store.path.parent
    s = source(
        provider=provider,
        board=URL if provider == "workday" else "synthetic",
        verification_status="blocked",
        enabled=False,
        official_careers_url="https://jobs.example.com/jobs",
    )
    (root / "catalog.yaml").write_text(yaml.safe_dump({"sources": [s]}))
    (root / "proof.json").write_text(json.dumps(payload))
    return check_contract(feed.store.settings, "catalog.yaml", "synthetic", "proof.json")


def test_custom_contract_retains_locations_without_enabling(feed):
    row = {
        "@type": "JobPosting",
        "title": "Process Data Scientist",
        "url": "https://jobs.example.com/job/1",
        "jobLocation": [{"address": {"addressCountry": c}} for c in ["US", "CA"]],
    }
    report = check(feed, "custom", {"@graph": [row, row]})
    assert report["unique"] == 1 and report["records"][0]["countries"] == ["CA", "US"]
    assert not report["enabled"] and not report["coverage_verified"]
    for url in ["https://jobs.example.com.evil.org/a", "https://jobs.example.com/jobs/1?token=secret"]:
        with pytest.raises(InvariantError):
            check(feed, "custom", row | {"url": url})


def test_workday_contract_is_not_a_complete_live_check(feed):
    pages = [{"total": 21, "jobPostings": [card(i) for i in range(20)]}, {"total": 21, "jobPostings": [card(20)]}]
    result = check(feed, "workday", pages)
    assert result["unique"] == 21 and result["pages"] == 2 and not result["coverage_verified"]
    for rejected in [pages[:1], pages + pages, [pages[0], pages[0]], [pages[0], pages[1] | {"total": 22}]]:
        with pytest.raises(InvariantError):
            check(feed, "workday", rejected)
