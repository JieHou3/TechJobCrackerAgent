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


def frozen(feed, n):
    from intent_job_agent.discovery_store import scope_key

    path = feed.store.path.parent / "frozen.json"
    items = [
        row(
            f"https://careers.example/jobs/{i}",
            scope=scope_key(samples.BOARD),
            post_id=samples.stable_job_id("greenhouse", f"synthetic:{i}"),
            location="Seattle, WA",
        )
        for i in range(1, n + 1)
    ]
    path.write_text(json.dumps(dict(observations=items, cutoff="2026-01-05T12:01:00Z")), encoding="utf8")
    return path


def test_cutoff_rejects_inactive_ambiguous_merged_and_late(feed):
    path = frozen(feed, 6)
    feed.run(synthetic=[posting(i) for i in range(1, 6)] + [posting(7, url="https://careers.example/jobs/2")])
    db = feed.store.db
    db.execute("UPDATE job_observations SET state='closed' WHERE url='https://careers.example/jobs/1'")
    db.execute(
        "UPDATE job_observations SET job_id=(SELECT job_id FROM job_observations "
        "WHERE url='https://careers.example/jobs/3') WHERE url='https://careers.example/jobs/4'"
    )
    db.execute(
        "UPDATE job_observations SET first_seen_at='2026-01-05T12:02:00Z' WHERE url='https://careers.example/jobs/5'"
    )
    db.commit()
    report = read_audit(feed.store.settings, path.name)
    assert report["counts"]["matched"] == 4
    result = report["stages"]
    assert result["saved"] == 0
    assert [r["loss"] for r in result["records"]] == ["closed", "ambiguous", "identity", "identity", "late", "unknown"]
    assert read_audit(feed.store.settings, frozen(feed, 0).name)["stages"]["saved_fraction"] is None


def test_stage_receipts_are_bound_to_frozen_sample_and_version(feed):
    import hashlib

    path = frozen(feed, 10)
    feed.run(synthetic=[posting(i) for i in range(1, 9)])
    stages = []
    for i, (scope, post, version) in enumerate(
        feed.store.db.execute("SELECT scope,post_id,version_hash FROM job_observations ORDER BY post_id"), 1
    ):
        stages.append(
            dict(
                scope=scope,
                post_id=post,
                version=version,
                screened_at="2026-01-05T12:00:10Z",
                decision="excluded" if i == 8 else "retained",
                reviewed_at="2026-01-05T12:00:20Z" if i <= 6 else None,
            )
        )
    receipt = path.with_name("proof.json")

    def run():
        receipt.write_text(
            json.dumps(
                dict(
                    sample_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), collector="synthetic-v1", events=stages
                )
            ),
            encoding="utf8",
        )
        return read_audit(feed.store.settings, path.name, receipt.name)["stages"]

    before = run()
    assert [before[k] for k in ("denominator", "saved", "screened", "reviewable")] == [10, 8, 7, 6]
    stages[6]["reviewed_at"] = "2026-01-05T12:01:01Z"
    assert run()["reviewable"] == 6
    stages[6]["reviewed_at"] = "2026-01-05T12:01:00Z"
    assert run()["reviewable"] == 7 and before["reviewable"] == 6
    stages[0]["version"] = "stale"
    assert run()["screened"] == 6
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(InvariantError, match="digest"):
        read_audit(feed.store.settings, path.name, receipt.name)


def test_later_observation_cannot_prove_historical_outcome(feed):
    from datetime import timedelta

    path = frozen(feed, 1)
    feed.run(synthetic=[posting(1)])
    report = read_audit(feed.store.settings, path.name)["stages"]
    assert report["saved"] == 1 and report["reviewable"] == 0
    feed.now += timedelta(minutes=2)
    feed.run(synthetic=[posting(1)])
    after = read_audit(feed.store.settings, path.name)["stages"]
    assert after["records"][0]["loss"] == "unknown"
    assert after["denominator"] == 1 and after["saved"] == 0
