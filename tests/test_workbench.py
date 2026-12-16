"""Synthetic discovery ledger. No live collection or application writes."""

import json
import sqlite3
from contextlib import closing

import pytest

from intent_job_agent import workbench as wb
from intent_job_agent.discovery_store import SCHEMA


@pytest.fixture
def pilot(tmp_path):
    source, state = tmp_path / "pilot.db", tmp_path / "private"
    with closing(sqlite3.connect(source)) as db, db:
        for sql in SCHEMA:
            db.execute(sql)
        db.execute("insert into discovery_schema values(1)")
        observe(db, "a", 1)
        observe(db, "b", 1)
    return source, state


def observe(db, key, run, status="complete", state="active"):
    at = f"2026-12-15T17:{run:02d}:00+00:00"
    db.execute("insert into discovery_source_runs values(?,?,1,?,null)", (run, key, status))
    if status != "complete":
        return
    db.execute("insert or replace into discovery_sources values(?,'lever','x','X',?,?)", (key, run, at))
    url = "https://jobs.lever.co/x/" + key
    version = str(run)
    data = json.dumps(
        dict(
            id=key,
            company="X",
            title="ML Engineer Intern",
            url=url,
            location="CA",
            source="lever",
            board="x",
            description="Job description.",
        )
    )
    db.execute("insert into job_versions values(?,?,?,?,?)", (key, key, version, at, data))
    db.execute(
        """insert or replace into job_observations
    values(?,?,?,?,?,?,?,null,null,null,0,?,null,?,?)""",
        (key, key, key, at, at, run, url, version, state, run),
    )
    db.execute("insert into analysis_queue values(?,?,'v',?,?,'analysis_pending')", (key, version, key, key))
    db.execute(
        "insert into discovery_events values(?,?,?,?,?)",
        (run, key, key, "baseline" if run == 1 else "changed", json.dumps(dict(version_hash=version))),
    )


def test_partial_and_replay(pilot):
    source, state = pilot
    before = source.read_bytes()
    assert wb.sync(*pilot)["active"] == 2
    assert wb.sync(*pilot)["added"] == 0
    assert source.read_bytes() == before
    with closing(sqlite3.connect(source)) as db, db:
        observe(db, "a", 2)
        observe(db, "b", 2, "failed")
    report = wb.sync(*pilot)
    assert (report["active"], report["added"], report["isolated"]) == (2, 1, 1)
    assert report["sources"]["b"]["run"] == 1
    assert report["sources"]["b"]["attempt"] == "failed"
    with closing(sqlite3.connect(source)) as db, db:
        observe(db, "a", 3, state="missing")
    assert wb.sync(*pilot)["active"] == 1
    assert wb.sync(*pilot)["isolated"] == 3


def test_crash_and_rewind(pilot, monkeypatch):
    source, state = pilot
    with monkeypatch.context() as m:
        m.setattr(wb, "_topics", lambda *_: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            wb.sync(*pilot)
    assert wb.sync(*pilot)["baseline"]
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("update discovery_sources set last_complete_run=0")
    with pytest.raises(ValueError):
        wb.sync(*pilot)
    with pytest.raises(sqlite3.Error):
        wb.sync(state / "absent", state)
    assert not (state / "absent").exists()
