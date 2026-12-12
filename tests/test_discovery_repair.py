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


def collision(feed, protected=False):
    feed.run(synthetic=[posting(1), posting(2)])
    path = pilot(feed)
    with closing(sqlite3.connect(path)) as db:
        feed.store.db.backup(db)
        first, second = sorted(row[0] for row in db.execute("SELECT job_id FROM job_observations"))
        for table in ("job_observations", "discovery_job_links", "analysis_queue"):
            db.execute(f"UPDATE {table} SET job_id=?", (first,))
        db.execute("DELETE FROM jobs WHERE id=?", (second,))
        db.execute("DELETE FROM analysis_queue WHERE post_id=?", (second,))
        if protected:
            db.execute("INSERT INTO applications VALUES (?, 'applied','d','d','')", (first,))
        db.commit()
    return path


def test_isolated_rebuild_restores_identity_queue_and_idempotence(feed):
    from intent_job_agent.discovery_repair import _split, build_copy

    path = collision(feed)
    result = build_copy(settings(feed, path))
    assert result["restored"] == 1
    with closing(sqlite3.connect(path.parent / result["candidate"])) as db:
        assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM analysis_queue").fetchone()[0] == 2
        for table in ("job_observations", "discovery_job_links", "analysis_queue"):
            assert db.execute(f"SELECT count(*) FROM {table} WHERE post_id<>job_id").fetchone()[0] == 0
        assert _split(db) == 0
        assert db.execute("SELECT count(*) FROM discovery_repair_map").fetchone()[0] == 1
    assert len(repair_plan(settings(feed, path))["groups"]) == 1


def test_refuse_history_with_application(feed):
    from intent_job_agent.discovery_repair import build_copy

    path = collision(feed, protected=True)
    with pytest.raises(InvariantError):
        build_copy(settings(feed, path))
    assert repair_plan(settings(feed, path))["counts"]["applications"] == 1


def test_rebuild_rolls_back_on_late_failure(feed):
    from intent_job_agent.discovery_repair import _split

    path = collision(feed)
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TRIGGER fail BEFORE UPDATE ON discovery_job_links BEGIN SELECT RAISE(ABORT,'stop'); END")
        with pytest.raises(sqlite3.IntegrityError):
            _split(db)
        assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1
        assert db.execute("SELECT count(DISTINCT job_id) FROM job_observations").fetchone()[0] == 1


@pytest.mark.parametrize("reverse", [False, True])
def test_location_paths_survive_old_identity_and_source_order(feed, reverse):
    from intent_job_agent.discovery_eligibility import read_eligibility

    ca = posting(11, title="Data Engineer Intern", req="shared")
    us = posting(12, title="Data Engineer Intern", req="shared")
    ca["location"]["name"] = "Toronto, Canada"
    feed.run(synthetic=[us, ca] if reverse else [ca, us])
    with feed.store.db:
        feed.store.db.execute("UPDATE job_observations SET job_id=(SELECT min(job_id) FROM job_observations)")
    results = read_eligibility(feed.store.settings, None, 10)["results"]
    assert len(results) == 2
    by_url = {row["url"]: row for row in results}
    assert by_url[us["absolute_url"]]["status"] == "potentially_eligible"
    assert by_url[ca["absolute_url"]]["status"] == "excluded"
    assert len({r["post_id"] for r in results}) == 2
    assert all(r["identity_review"] for r in results)


def test_verify_requires_new_complete_snapshot(feed):
    from intent_job_agent.discovery_repair import build_copy, verify_copy

    path = collision(feed)
    config = settings(feed, path)
    result = build_copy(config)
    assert verify_copy(config, result["candidate"])["waiting"] == 1
    with closing(sqlite3.connect(path)) as db:
        db.execute("UPDATE discovery_sources SET last_complete_run=2")
        db.execute("UPDATE job_observations SET last_seen_run=2")
        db.execute("INSERT INTO discovery_runs VALUES(2,'later','done')")
        db.execute("INSERT INTO discovery_source_runs SELECT 2,scope,ordinal,status,report FROM discovery_source_runs")
        db.commit()
    report = verify_copy(config, result["candidate"])
    assert report["waiting"] == 0
    assert report["outcomes"] == {"unchanged": 2}
    with pytest.raises(InvariantError):
        verify_copy(config, "../discovery.sqlite")


def test_offline_rehearsal_recovers_writer_and_preserves_original(feed):
    from intent_job_agent.discovery_lock import collection_lock
    from intent_job_agent.discovery_rehearsal import rehearse

    path = collision(feed)
    config = settings(feed, path)
    before = repair_plan(config)
    with collection_lock(path):
        with pytest.raises(InvariantError, match="busy"):
            rehearse(config)
    report = rehearse(config)
    assert report["restored"] == 1 and report["writer_recovered"]
    assert report["rollback_preserved"] and not report["installed"]
    assert before == repair_plan(config)
    assert not list(path.parent.glob("rehearsal-*"))
    with pytest.raises(InvariantError):
        rehearse(feed.store.settings)
