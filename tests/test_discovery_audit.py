"""Synthetic holdout validation."""

import json

import pytest

from intent_job_agent.discovery_audit import read_audit
from intent_job_agent.domain import InvariantError

from . import test_incremental_discovery as samples
from .test_incremental_discovery import posting

feed_fixture = samples.feed


def row(url, **kwargs):
    return {
        "url": url,
        "company": "Synthetic",
        "role_family": "ai",
        "stream": "new_grad",
        "source": "synthetic holdout",
        "observed_at": "2026-01-05T12:00:00Z",
        "verified_open": True,
        "in_scope": True,
        "evidence": "Synthetic requirements reviewed.",
    } | kwargs


def test_holdout_rates_exclude_pending_closed_duplicates_and_match_official_urls(feed):
    feed.run(synthetic=[posting(1)])
    path = feed.store.path.parent / "holdout.json"
    rows = [
        row("https://careers.example/jobs/1?utm_source=holdout"),
        row("https://careers.example/jobs/1"),
        row("https://careers.example/jobs/2"),
        row("https://careers.example/jobs/3", verified_open=None),
        row("https://careers.example/jobs/4", verified_open=False),
    ]
    path.write_text(json.dumps({"observations": rows}), encoding="utf-8")
    out = read_audit(feed.store.settings, path.name)
    assert out["counts"] == {
        "input": 5,
        "unique_links": 4,
        "denominator": 2,
        "matched": 1,
        "not_found": 1,
        "ambiguous": 0,
        "pending": 1,
        "out_of_scope": 1,
        "conflicting": 0,
    }
    assert out["recall"] == 0.5
    assert not out["sample_target_met"]
    assert sorted(out["by_role"]["ai"].values()) == [1, 2]


def test_invalid_or_conflicting_evidence_cannot_enter_denominator(feed):
    path = feed.store.path.parent / "holdout.json"
    a = row("https://careers.example/jobs/1")
    path.write_text(json.dumps({"observations": [a, a | {"in_scope": False}]}), encoding="utf-8")
    out = read_audit(feed.store.settings, path.name)
    assert out["recall"] is None and out["counts"]["conflicting"] == 1
    path.write_text(json.dumps({"observations": [a | {"evidence": ""}]}), encoding="utf-8")
    with pytest.raises(InvariantError):
        read_audit(feed.store.settings, path.name)
