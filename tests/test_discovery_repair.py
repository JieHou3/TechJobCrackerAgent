"""Synthetic historical collisions. Never open the daily workspace."""

import sqlite3
from contextlib import closing

import pytest

from intent_job_agent.discovery_repair import repair_plan
from intent_job_agent.domain import InvariantError

from . import test_incremental_discovery as samples
from .test_incremental_discovery import posting

feed_fixture = samples.feed


def pilot(feed):
    folder = feed.store.path.parent / "discovery-pilot"
    folder.mkdir()
    return folder / "discovery.sqlite"


def settings(feed, path):
    base = feed.store.settings
    return base.model_copy(
        update={"storage": base.storage.model_copy(update={"db_path": str(path), "data_dir": str(path.parent)})}
    )


def test_plan_requires_isolated_target(feed):
    feed.run(synthetic=[posting(1)])
    with pytest.raises(InvariantError):
        repair_plan(feed.store.settings)
    path = pilot(feed)
    with pytest.raises(InvariantError):
        repair_plan(settings(feed, path))
    assert not path.exists()


def test_plan_wal_snapshot_and_history(feed):
    feed.run(synthetic=[posting(1), posting(2), posting(3)])
    path = pilot(feed)
    with closing(sqlite3.connect(path)) as db:
        feed.store.db.backup(db)
        db.execute("PRAGMA journal_mode=WAL")
        old = db.execute("SELECT min(job_id) FROM job_observations").fetchone()[0]
        db.execute("UPDATE job_observations SET job_id=?", (old,))
        db.execute("INSERT INTO applications VALUES (?, 'applied', 'd', 'd', 'private')", (old,))
        db.execute("DELETE FROM job_versions WHERE rowid=1")
        db.commit()
        changes = db.execute("PRAGMA data_version").fetchone()
        db.execute("INSERT INTO applications VALUES ('uncommitted','pending','d','d','')")
        report = repair_plan(settings(feed, path), backup=True)
        assert report["postings"] == 3
        assert report["missing_versions"] == 1
        assert report["groups"][0]["job_id"] == old
        assert report["groups"][0]["references"]["applications"] == 1
        assert len(report["groups"][0]["post_ids"]) == 3
        assert "private" not in str(report)
        assert db.execute("PRAGMA data_version").fetchone() == changes
        with closing(sqlite3.connect(path.parent / report["snapshot"])) as saved:
            assert saved.execute("SELECT count(*) FROM applications").fetchone()[0] == 1
        assert repair_plan(settings(feed, path))["groups"] == report["groups"]


def test_plan_clean_ledger_and_refuse_existing_destination(feed):
    feed.run(synthetic=[posting(1)])
    path = pilot(feed)
    with closing(sqlite3.connect(path)) as db:
        feed.store.db.backup(db)
    assert not repair_plan(settings(feed, path))["groups"]
    (path.parent / "repair-snapshots").write_text("reserved")
    with pytest.raises(InvariantError):
        repair_plan(settings(feed, path), backup=True)
