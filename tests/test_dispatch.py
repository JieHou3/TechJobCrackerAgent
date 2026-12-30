"""Synthetic local delivery interleavings. No external channel is opened."""

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta

import pytest

from intent_job_agent import workbench_alerts as alerts

from . import test_workbench as samples

pilot = samples.pilot
T = datetime.fromisoformat("2026-12-11T18:00:00+00:00")


def change(pilot, key, run):
    with closing(sqlite3.connect(pilot[0])) as db, db:
        samples.observe(db, key, run)
        db.execute(
            "update discovery_events set data=json_set(data,'$.last_seen_at',?) where run_id=? and scope=?",
            (T.isoformat(), run, key),
        )


def fake(calls):
    return ("fake", "fixture", lambda text: calls.append(text) or "ok")


@pytest.mark.parametrize("web_first", [True, False])
def test_single_dispatcher(pilot, web_first):
    calls = []
    with closing(sqlite3.connect(pilot[0])) as db, db:
        db.execute("create table discovery_ticks(slot,state,finished_at,missed_slots,report)")
        db.execute("insert into discovery_ticks values(?,'success','done',0,null)", (T.isoformat(),))
    if web_first:
        alerts.cycle(*pilot, T)
    with alerts.dispatcher(pilot[1], fake(calls)) as target:
        alerts.cycle(*pilot, T, target)
        with pytest.raises(RuntimeError), alerts.dispatcher(pilot[1], fake(calls)):
            pass
        change(pilot, "a", 2)
        assert alerts.observe(*pilot, T + timedelta(seconds=15)) is None
        alerts.cycle(*pilot, T + timedelta(seconds=20))
        alerts.cycle(*pilot, T + timedelta(seconds=30), target)
        alerts.cycle(*pilot, T + timedelta(seconds=60), target)
    assert len(calls) == 1
    change(pilot, "b", 3)
    alerts.observe(*pilot, T + timedelta(seconds=90))
    with alerts.dispatcher(pilot[1], fake(calls)) as target:
        alerts.cycle(*pilot, T + timedelta(seconds=120), target)
    assert len(calls) == 1


def test_real_process_contention(pilot):
    import subprocess
    import sys

    script = """
import sys
from pathlib import Path
from intent_job_agent.workbench_alerts import dispatcher
try:
    with dispatcher(Path(sys.argv[1]),("fake","fixture",None)):
        print("free")
except RuntimeError:
    print("busy")
"""

    def probe():
        return subprocess.check_output([sys.executable, "-c", script, str(pilot[1])], text=True, timeout=20).strip()

    with alerts.dispatcher(pilot[1], fake([])):
        assert probe() == "busy"
    assert probe() == "free"


def ready(pilot):
    with closing(sqlite3.connect(pilot[0])) as db, db:
        db.execute("create table discovery_ticks(slot,state,finished_at,missed_slots,report)")
        db.execute("insert into discovery_ticks values(?,'success','done',0,null)", (T.isoformat(),))


def test_late_same_run_gets_own_receipt(pilot):
    from intent_job_agent.workbench_report import report

    ready(pilot)
    calls = []
    with alerts.dispatcher(pilot[1], fake(calls)) as target:
        alerts.cycle(*pilot, T, target)
        change(pilot, "a", 2)
        alerts.cycle(*pilot, T + timedelta(seconds=5), target)
        change(pilot, "b", 2)
        alerts.cycle(*pilot, T + timedelta(seconds=30), target)
        assert report(pilot[1])["channel_samples"] == 1
        for i in (70, 140):
            alerts.cycle(*pilot, T + timedelta(seconds=i), target)
    assert len(set(calls)) == len(calls) == 2
    assert report(pilot[1])["channel_samples"] == 2
    assert report(pilot[1])["accepted_messages"] == 2


def test_interrupt_preserves_exact_members(pilot):
    from intent_job_agent.workbench import private

    ready(pilot)

    def stop(_):
        raise KeyboardInterrupt

    with alerts.dispatcher(pilot[1], ("fake", "fixture", stop)) as target:
        alerts.cycle(*pilot, T, target)
        change(pilot, "a", 2)
        change(pilot, "b", 2)
        with pytest.raises(KeyboardInterrupt):
            alerts.cycle(*pilot, T + timedelta(seconds=5), target)
        alerts.cycle(*pilot, T + timedelta(seconds=80), target)
    with closing(private(pilot[1])) as db:
        assert [
            tuple(r)
            for r in db.execute("""select post,version,status from message_members
                join attempts using(batch,channel,recipient) order by post""")
        ] == [("a", "2", "unknown"), ("b", "2", "unknown")]


def test_one_message_two_postings(pilot):
    from intent_job_agent.workbench_report import report

    ready(pilot)
    calls = []
    with alerts.dispatcher(pilot[1], fake(calls)) as target:
        alerts.cycle(*pilot, T, target)
        for key in ("a", "b"):
            change(pilot, key, 2)
        alerts.cycle(*pilot, T + timedelta(seconds=10), target)
    assert len(calls) == 1 and "2 candidates" in calls[0]
    metrics = report(pilot[1])
    assert metrics["accepted_messages"] == 1 and metrics["channel_samples"] == 2


@pytest.mark.parametrize("first,count", [("fixture", 2), ("other", 1), (None, 1)])
def test_recovery_restart(pilot, first, count):
    ready(pilot)
    calls = []
    alerts.cycle(*pilot, T)
    with closing(sqlite3.connect(pilot[0])) as db, db:
        db.execute("update discovery_ticks set state='running',missed_slots=5,report=null")
    change(pilot, "a", 2)
    target = ("fake", first, fake(calls)[2]) if first else None
    alerts.cycle(*pilot, T + timedelta(seconds=5), target)
    assert not calls
    change(pilot, "b", 2)
    with closing(sqlite3.connect(pilot[0])) as db, db:
        db.execute("update discovery_ticks set state='success',report=json_object('run_id',2)")
    for i in (71, 140):
        alerts.cycle(*pilot, T + timedelta(seconds=i), fake(calls))
    assert len(calls) == 1 and f"{count} candidates" in calls[0]


def test_interrupted_recovery_waits_then_releases_on_same_slot_retry(pilot):
    ready(pilot)
    calls = []
    alerts.cycle(*pilot, T)
    with closing(sqlite3.connect(pilot[0])) as db, db:
        db.execute(
            "update discovery_ticks set state='running',missed_slots=5,report=json_object('run_id',2,'missed_slots',5)"
        )
    change(pilot, "a", 2)
    for seconds in (5, 80):
        alerts.cycle(*pilot, T + timedelta(seconds=seconds), fake(calls))
    assert not calls
    with closing(sqlite3.connect(pilot[0])) as db, db:
        db.execute("create table discovery_tick_interruptions as select slot,report from discovery_ticks")
        db.execute("update discovery_ticks set state='success',report=json_object('run_id',3)")
    for seconds in (150, 220):
        alerts.cycle(*pilot, T + timedelta(seconds=seconds), fake(calls))
    assert len(calls) == 1


def test_serial_recovery_leaves_previous_run_available(pilot):
    ready(pilot)
    calls = []
    alerts.cycle(*pilot, T)
    with closing(sqlite3.connect(pilot[0])) as db, db:
        db.execute("alter table discovery_ticks add column started_at text")
        db.execute("update discovery_ticks set started_at=slot,state='running',missed_slots=5")
        db.execute("insert into discovery_runs values(2,?,null)", ((T - timedelta(hours=1)).isoformat(),))
        db.execute("insert into discovery_runs values(3,?,null)", (T.isoformat(),))
    change(pilot, "a", 2)
    change(pilot, "b", 3)
    alerts.cycle(*pilot, T + timedelta(seconds=5), fake(calls))
    assert len(calls) == 1 and "1 candidates" in calls[0]
    with closing(sqlite3.connect(pilot[0])) as db, db:
        db.execute("update discovery_ticks set state='partial',report=json_object('run_id',3)")
    alerts.cycle(*pilot, T + timedelta(seconds=70), fake(calls))
    assert len(set(calls)) == 2


@pytest.mark.parametrize("value", ["needs_future_sponsorship: true", "[broken", None])
def test_stale_before_sync(pilot, value, monkeypatch):
    from intent_job_agent import workbench_evidence, workbench_report, workbench_review, workbench_web

    ready(pilot)
    source, state = pilot
    alerts.cycle(*pilot, T)
    card = workbench_web.snapshot(state)["cards"][0]
    req = dict(
        post=card["post"],
        version=card["version"],
        expected=0,
        stamp=card["stamp"],
        action="prepare",
        note="",
        priority="high",
        refs=[],
        seconds=1,
    )
    workbench_review.save(state, req)
    assert workbench_report.handoff(state)

    def mutate():
        if value is None:
            monkeypatch.setattr(workbench_evidence, "RULES", "next")
        else:
            (state / "eligibility.yaml").write_text(value, encoding="utf8")

    original = alerts.sync

    def race(*args, **kwargs):
        result = original(*args, **kwargs)
        mutate()
        return result

    monkeypatch.setattr(alerts, "sync", race)
    change(pilot, "b" if card["post"] == "a" else "a", 2)
    calls = []
    alerts.cycle(*pilot, T + timedelta(seconds=5), fake(calls))
    assert not calls
    assert not workbench_report.handoff(state)
    with pytest.raises(ValueError):
        workbench_review.save(state, req | dict(expected=1))
