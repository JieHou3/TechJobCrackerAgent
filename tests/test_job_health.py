import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

from intent_job_agent.job_health import report


def test_synthetic_pilot_health(tmp_path):
    now = datetime(2026, 12, 24, 19, tzinfo=UTC)
    src = tmp_path / "source.sqlite"
    with closing(sqlite3.connect(src)) as d, d:
        d.executescript("""CREATE TABLE discovery_sources(scope,last_complete_run,last_complete_at);
        CREATE TABLE discovery_ticks(slot,state,report);""")
        d.executemany(
            "INSERT INTO discovery_sources VALUES(?,?,?)", [("SECRET", 10, now.isoformat()), ("B", 8, now.isoformat())]
        )
        d.execute("INSERT INTO discovery_ticks VALUES(?,?,'{}')", (now.isoformat(), "success"))
    with closing(sqlite3.connect(tmp_path / "workbench.sqlite")) as w, w:
        w.executescript("""CREATE TABLE meta(key,value);CREATE TABLE progress(scope,run);
        INSERT INTO progress VALUES('SECRET',10),('B',8);
        CREATE TABLE pulses(at,condition); CREATE TABLE attempts(status); CREATE TABLE outbox(status);
        INSERT INTO outbox VALUES('proposed');""")
        w.execute("INSERT INTO meta VALUES('origin',?)", (str(src.resolve()),))
        w.execute("INSERT INTO pulses VALUES(?,?)", (now.isoformat(), "ok"))

    def view(clock=now):
        return report(src, tmp_path, None, clock)

    text = view()
    assert "同步落后 0/2" in text and "候选 1" in text and "尝试 0" in text
    assert "SECRET" not in text and str(tmp_path) not in text
    assert "心跳过期" in view(now + timedelta(minutes=6))
    assert "采集过期" in view(now + timedelta(hours=2))
    with closing(sqlite3.connect(src)) as d, d:
        d.execute("UPDATE discovery_sources SET last_complete_run=9 WHERE scope='B'")
    assert "同步落后 1/2" in view()
    assert "等待今日采集" in view(now + timedelta(hours=21))
    with closing(sqlite3.connect(src)) as d, d:
        d.execute("UPDATE discovery_sources SET last_complete_at=NULL WHERE scope='B'")
    assert "数据不可用" in view()
    with closing(sqlite3.connect(src)) as d, d:
        d.execute(
            "UPDATE discovery_sources SET last_complete_at=? WHERE scope='B'", ((now - timedelta(hours=2)).isoformat(),)
        )
        d.execute("UPDATE discovery_ticks SET report=?", ('{"intervals":{"SECRET":30,"B":30}}',))
    assert "来源超时 1" in view()
    with closing(sqlite3.connect(tmp_path / "workbench.sqlite")) as w, w:
        w.execute("INSERT INTO progress VALUES('orphan',1)")
    assert "数据不可用" in view()
    src.unlink()
    assert "数据不可用" in view() and not src.exists()


def test_reject_input_as_output(tmp_path, monkeypatch):
    import sys

    import pytest

    from intent_job_agent.job_health import main

    dest = tmp_path / "JobHealth.txt"
    dest.write_text("original")
    monkeypatch.setattr(
        sys, "argv", ["health", "--source", str(dest), "--state", str(tmp_path), "--folder", str(tmp_path)]
    )
    with pytest.raises(SystemExit):
        main()
    assert dest.read_text() == "original"
