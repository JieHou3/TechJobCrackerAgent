"""Synthetic fixtures for the two Simplify published snapshot contracts."""

import json
from datetime import UTC, datetime

import pytest

from intent_job_agent.discovery_curated import ingest, parse_snapshot, status
from intent_job_agent.discovery_store import migrate
from intent_job_agent.domain import InvariantError

from . import test_incremental_discovery as samples

feed_fixture = samples.feed

AT = datetime(2026, 12, 11, tzinfo=UTC)
URL = "https://boards.greenhouse.io/synthetic/jobs/123"


def row(**changes):
    return {
        "id": "synthetic-1",
        "company_name": "Synthetic",
        "title": "ML Research Intern",
        "url": URL + "?utm_source=simplify",
        "category": "AI/ML/Data",
        "locations": ["San Diego, CA", "Remote"],
        "terms": ["Summer 2027"],
        "sponsorship": "Other",
        "date_posted": 1796900000,
        "active": True,
        "is_visible": True,
    } | changes


def snapshot(path, rows):
    path.write_text(json.dumps(rows), encoding="utf-8")
    return parse_snapshot(path)


def test_active_visible_safe_and_source_dates(tmp_path):
    shots = snapshot(
        tmp_path / "synthetic.json",
        [row(), row(is_visible=False), row(active=False), row(url=URL + "?token=private"), row(locations=None)],
    )
    assert shots.total == 5
    assert shots.rejected == 2
    assert len(shots.observations) == 1
    result = shots.observations[0]
    assert result["url"] == URL
    assert result["source_reported_at"].endswith("+00:00")
    assert result["terms"] == ["Summer 2027"]
    assert result["locations"] == ["San Diego, CA", "Remote"]


@pytest.mark.parametrize("payload", [{}, [], [row(active="true")], [row(url="file:///unsafe")]])
def test_invalid_snapshot_does_not_create_data(tmp_path, payload):
    with pytest.raises(InvariantError):
        snapshot(tmp_path / "synthetic.json", payload)


def test_revision_is_idempotent_and_preserves_roles_and_official_reconciliation(feed, tmp_path):
    store = feed.store
    migrate(store)
    content = snapshot(tmp_path / "synthetic.json", [row(), row(id="duplicate")])
    first = ingest(store, "internship", "a" * 40, content, AT)
    assert first["inserted"]
    assert first["snapshot"]["leads"] == 1
    assert first["snapshot"]["verified"] == 0
    assert not ingest(store, "internship", "a" * 40, content, AT)["inserted"]
    ingest(store, "new-grad", "b" * 40, content, AT)
    latest = snapshot(tmp_path / "synthetic.json", [row(id="replacement", title="New title")])
    with pytest.raises(InvariantError):
        ingest(store, "internship", "a" * 40, latest, AT)
    ingest(store, "internship", "c" * 40, latest, AT)
    ingest(store, "internship", "a" * 40, content, AT)
    store.db.execute("INSERT INTO discovery_job_links VALUES (?,?,?,?)", ("job", "board", "123", URL))
    result = status(store.db, None, 20)
    assert {entry["revision"] for entry in result["snapshots"]} == {"b" * 40, "c" * 40}
    assert {entry["verified"] for entry in result["snapshots"]} == {1}
    assert {entry["job_id"] for entry in result["leads"]} == {"job"}
    assert {entry["observation"]["title"] for entry in result["leads"]} == {"ML Research Intern", "New title"}
    store.db.execute("INSERT INTO discovery_job_links VALUES (?,?,?,?)", ("other", "other", "123", URL))
    assert status(store.db, "new-grad", 1)["leads"][0]["status"] == "ambiguous"
