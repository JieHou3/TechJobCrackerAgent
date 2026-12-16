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


def test_inbox(pilot):
    from intent_job_agent import workbench_web as web

    source, state = pilot
    with closing(sqlite3.connect(source)) as db, db:
        for i in range(11):
            observe(db, f"id{i}", 1)
    wb.sync(*pilot)
    before = (state / "workbench.sqlite").read_bytes()
    feed = web.snapshot(state)
    assert len(feed["cards"]) == 13
    assert len({c["post"] for c in feed["cards"]}) == 13
    c = feed["cards"][0]
    assert web.detail(state, c["post"], c["version"])["description"] == "Job description."
    assert web.detail(state, c["post"], "old") is None
    assert (state / "workbench.sqlite").read_bytes() == before


@pytest.mark.parametrize(
    "url",
    [
        "file:///x",
        "javascript:alert(1)",
        "https://127.0.0.1",
        "https://a.local",
        "https://user@foo.com",
        "https://good.com\\@evil.com",
        "https://[::1]",
        "https://0x7f.1",
        "https://host.test.com:80/",
    ],
)
def test_reject_link(url):
    from intent_job_agent.workbench_web import public_link

    assert public_link(url) is None


def test_full_paging_and_host(pilot):
    import threading

    import httpx
    from playwright.sync_api import sync_playwright

    from intent_job_agent.workbench_web import server

    source, state = pilot
    with closing(sqlite3.connect(source)) as db, db:
        for i in range(11):
            observe(db, f"id{i}", 1)
    wb.sync(*pilot)
    with server(state) as http, sync_playwright() as pw:
        threading.Thread(target=http.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{http.server_port}/"
        try:
            assert httpx.get(url + "feed", headers={"host": "external.example"}, trust_env=False).status_code == 403
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.goto(url)
            page.wait_for_selector("aside a")
            assert page.locator(".row").count() == 10
            page.click("#next")
            assert page.locator(".row").count() == 3
            page.fill("#q", "id10")
            assert page.locator(".row").count() == 1
            assert "id10" in page.locator("#detail").inner_text()
            browser.close()
        finally:
            http.shutdown()
