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
