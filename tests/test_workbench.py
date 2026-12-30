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
            location="Chicago, IL",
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
    with server(state, review=True) as http, sync_playwright() as pw:
        threading.Thread(target=http.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{http.server_port}/"
        try:
            assert httpx.get(url + "feed", headers={"host": "external.example"}, trust_env=False).status_code == 403
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.goto(url)
            page.wait_for_selector("aside a")
            assert page.locator(".row").count() == 10
            assert page.locator("#tiles button").count() == 4
            page.locator("#tiles button").last.click()
            assert page.locator(".row").count() == 0
            page.click("#reset")
            page.click("#next")
            assert page.locator(".row").count() == 3
            page.fill("#q", "id10")
            assert page.locator(".row").count() == 1
            assert "id10" in page.locator("#detail").inner_text()
            page.wait_for_selector("#save")
            page.select_option("#action", "prepare")
            page.fill("input[placeholder^=本人]", "synthetic correction")
            page.click("#save")
            page.wait_for_selector("#notice:not(:empty)", timeout=5000)
            page.reload()
            page.wait_for_selector("#save")
            page.select_option("#queue", "prepare")
            assert page.locator(".row").count() == 1
            with page.expect_download() as downloaded:
                page.get_by_text("导出申请准备清单", exact=False).click()
            raw = downloaded.value.path().read_bytes()
            assert raw.startswith(b"\xef\xbb\xbf")
            assert "Job description." in raw.decode("utf-8-sig").splitlines()
            page.click("#compare summary")
            page.locator("#comparison").filter(has_text="未抽查").wait_for(timeout=5000)
            assert len(page.locator("#comparison").inner_text().splitlines()) >= 6
            page.click("#metrics summary")
            page.locator("#stats").filter(has_text="P95").wait_for(timeout=5000)
            assert "synthetic correction" in page.locator("aside details").text_content()
            browser.close()
        finally:
            http.shutdown()


def test_qualifications_and_cache(pilot):
    from intent_job_agent.workbench_web import detail, snapshot

    source, state = pilot
    state.mkdir()
    (state / "eligibility.yaml").write_text("needs_future_sponsorship: true", encoding="utf8")
    with closing(sqlite3.connect(source)) as db, db:
        for key, text, title in [
            ("a", "Must be pursuing a Master's or PhD degree.", "ML Engineer PhD Intern"),
            ("b", "A PhD in Economics is required.", "Economics Intern"),
            ("c", "We do not offer visa sponsorship.", "Data Engineer Intern"),
            ("d", "Export control restrictions may apply.", "Senior Data Scientist"),
            ("e", "Export control restrictions may apply.", "Data Scientist II"),
        ]:
            if key not in ("a", "b"):
                observe(db, key, 1)
            db.execute(
                "UPDATE job_versions SET data=json_set(data,'$.description',?,'$.title',?) WHERE post_id=?",
                (text, title, key),
            )
    assert wb.sync(*pilot)["assessed"] == 5
    assert wb.sync(*pilot)["assessed"] == 0
    cards = {c["post"]: c for c in snapshot(state)["cards"]}
    assert cards["a"]["priority"] == "review"
    assert cards["a"]["families"] == ["ai"]
    assert cards["c"]["priority"] == cards["d"]["priority"] == "excluded"
    assert cards["e"]["priority"] == "broad"
    assert "export_controls" in cards["e"]["reasons"]
    for post in ("a", "b"):
        evidence = detail(state, post, "1")["evidence"]
        assert any("Master" in item["quote"] for item in evidence) == (post == "a")
    (state / "eligibility.yaml").write_text("needs_future_sponsorship: false", encoding="utf8")
    assert wb.sync(*pilot)["assessed"] == 5


def test_original_time_only():
    from datetime import UTC, datetime, timedelta

    from intent_job_agent.workbench_evidence import recent

    now = datetime.now(UTC)
    assert not recent(None, now)
    assert not recent((now + timedelta(minutes=1)).isoformat(), now)
    assert recent((now - timedelta(hours=5)).isoformat(), now)
    assert not recent((now - timedelta(hours=6)).isoformat(), now)


def test_fifty_reviews_and_stale_writes(pilot):
    from intent_job_agent.workbench_review import save
    from intent_job_agent.workbench_web import detail, snapshot

    source, state = pilot
    with closing(sqlite3.connect(source)) as db, db:
        for i in range(48):
            observe(db, "s" + str(i), 1)
    wb.sync(*pilot)
    before = source.read_bytes()
    for card in snapshot(state)["cards"]:
        request = dict(
            post=card["post"],
            version="1",
            expected=0,
            action="later",
            note="check education",
            priority="normal",
            refs=[],
            stamp=card["stamp"],
        )
        save(state, request)
    assert source.read_bytes() == before
    assert len([c for c in snapshot(state)["cards"] if c["action"] == "later"]) == 50
    with pytest.raises(ValueError):
        save(state, request)
    post = request["post"]
    old = detail(state, post, "1")["history"][-1]
    request.update(expected=old["seq"], action="prepare", note="corrected", refs=["project-1"])
    save(state, request)
    history = detail(state, post, "1")["history"]
    assert len(history) == 2 and history[-1]["previous"] == "later"
    assert history[0]["note"] == "check education" and history[-1]["refs"] == ["project-1"]
    with closing(sqlite3.connect(source)) as db, db:
        observe(db, post, 2)
    with pytest.raises(ValueError):
        save(state, dict(request, expected=history[-1]["seq"]))
    wb.sync(*pilot)
    assert detail(state, post, "1") is None
    assert detail(state, post, "2")["history"][-1]["note"] == "corrected"
    assert next(c for c in snapshot(state)["cards"] if c["post"] == post)["action"] == "pending"


def test_local_review_permissions(pilot):
    import threading

    import httpx

    from intent_job_agent.workbench_web import server

    wb.sync(*pilot)
    with server(pilot[1], review=True) as http:
        threading.Thread(target=http.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{http.server_port}"
        try:
            with httpx.Client(base_url=url, trust_env=False) as client:
                feed = client.get("/feed").json()
                assert client.post("/review", json={}).status_code == 403
                headers = {"X-Inbox": feed["token"], "Origin": "https://evil.example"}
                assert client.post("/review", json={}, headers=headers).status_code == 403
                headers["Origin"] = url
                assert client.post("/review", json={"action": "submit"}, headers=headers).status_code == 409
        finally:
            http.shutdown()


def test_quiet_recovery_and_cancellation(pilot):
    from datetime import datetime

    from intent_job_agent.workbench_outbox import preview, replay

    source, state = pilot
    night = datetime.fromisoformat("2026-12-16T05:00:00+00:00")
    wb.sync(*pilot, now=night)
    assert preview(state) == []
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("CREATE TABLE discovery_ticks(slot,state,finished_at,missed_slots,report)")
        db.execute("INSERT INTO discovery_ticks VALUES('s','partial','f',4,?)", (json.dumps({"run_id": 2}),))
        for key in ("a", "b"):
            observe(db, key, 2)
        db.execute("UPDATE discovery_events SET kind='new' WHERE run_id=2")
    wb.sync(*pilot, now=night)
    wb.sync(*pilot, now=night)
    digest = preview(state)
    assert len(digest) == 1 and digest[0]["count"] == 2
    assert digest[0]["due"].startswith("2026-12-16T16:00")
    assert replay(state, 2)["digests"] == 1
    assert preview(state) == digest
    with closing(sqlite3.connect(source)) as db, db:
        for key in ("a", "b"):
            observe(db, key, 3, state="closed")
    assert wb.sync(*pilot, now=night)["notifications"]["cancelled"] == 2
    assert not preview(state)


def test_delivery_receipts_and_crash(pilot, monkeypatch):
    from intent_job_agent import workbench_outbox as ob

    source, state = pilot
    wb.sync(*pilot)
    with closing(sqlite3.connect(source)) as db, db:
        observe(db, "a", 2)
    with monkeypatch.context() as m:
        m.setattr(ob, "stage", lambda *_: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            wb.sync(*pilot)
    assert wb.sync(*pilot)["added"] == 1
    assert len(ob.preview(state)) == 1
    calls = []

    def fail():
        calls.append(1)
        raise TimeoutError

    assert ob.attempt(state, "fake", "unit", "a", fail) == "unknown"
    assert ob.attempt(state, "fake", "unit", "a", fail) == "unknown"
    assert len(calls) == 1

    def offline():
        raise ConnectionRefusedError

    assert ob.attempt(state, "fake", "unit", "b", offline) == "offline"
    assert ob.attempt(state, "fake", "unit", "c", lambda: "receipt") == "accepted"
    with pytest.raises(KeyboardInterrupt):
        ob.attempt(state, "fake", "unit", "d", lambda: (_ for _ in ()).throw(KeyboardInterrupt()))
    assert ob.attempt(state, "fake", "unit", "d", fail) == "unknown"
    assert len(calls) == 1


def test_health_transition_and_private_preview(pilot):
    from datetime import datetime, timedelta

    from intent_job_agent.workbench_alerts import cycle

    now = datetime.fromisoformat("2026-12-15T18:15:00+00:00")
    report = cycle(*pilot, now)
    assert report["health"] == "gap"
    assert cycle(*pilot, now)["incident"] is None
    with closing(sqlite3.connect(pilot[0])) as db, db:
        db.execute("CREATE TABLE discovery_ticks(slot,state,finished_at,missed_slots,report)")
        db.execute("INSERT INTO discovery_ticks VALUES(?, 'success','done',0,null)", (now.isoformat(),))
        observe(db, "a", 2)
    result = cycle(*pilot, now + timedelta(minutes=1))
    assert result["incident"] == "recovered" and result["sent"] == 0
    assert "Engineer" not in str(result) and "https" not in str(result)
    calls = []

    def send(text):
        return calls.append(text) or "test"

    for i in (2, 3):
        cycle(*pilot, now + timedelta(minutes=i), ("fake", "recipient", send))
    assert not calls
    with closing(sqlite3.connect(pilot[0])) as db, db:
        observe(db, "b", 3)
    for i in (4, 5):
        cycle(*pilot, now + timedelta(minutes=i), ("fake", "recipient", send))
    assert len(calls) == 1 and "Engineer" not in calls[0]
    from intent_job_agent.workbench_web import snapshot

    assert any(card["short"] in calls[0] for card in snapshot(pilot[1])["cards"])
    with closing(sqlite3.connect(pilot[0])) as db, db:
        observe(db, "b", 4)
    cycle(*pilot, now + timedelta(minutes=4, seconds=30), ("fake", "recipient", send))
    assert len(calls) == 1
    with closing(sqlite3.connect(pilot[0])) as db, db:
        observe(db, "b", 5, state="closed")
    cycle(*pilot, now + timedelta(minutes=6), ("fake", "recipient", send))
    assert len(calls) == 1


def test_telegram_recipient(monkeypatch):
    from intent_job_agent import workbench_alerts as alerts

    monkeypatch.setenv("TECHJOB_BOT_TOKEN", "12345:synthetic")
    monkeypatch.setenv("TECHJOB_CHAT_ID", "1234")
    calls = []

    def fake(token, method, payload):
        calls.append(method)
        return {"id": 1234, "type": "group"}

    monkeypatch.setattr(alerts, "_api", fake)
    with pytest.raises(ValueError):
        alerts.telegram("123")
    assert not calls
    with pytest.raises(ValueError):
        alerts.telegram("1234")
    assert calls == ["getChat"]

    def valid(token, method, payload):
        return {"id": 1234, "type": "private"} if method == "getChat" else {"message_id": 8, "chat": {"id": 1234}}

    monkeypatch.setattr(alerts, "_api", valid)
    assert alerts.telegram("1234")[2]("test") == "8"


def test_windows_preview_never_executes_message(monkeypatch):
    from types import SimpleNamespace

    from intent_job_agent import workbench_alerts as alerts

    def fake(args, **kwargs):
        assert kwargs["env"]["WORKBENCH_NOTICE"] == "synthetic only"
        assert "synthetic only" not in args[-1]
        assert "TECHJOB_BOT_TOKEN" not in kwargs["env"]
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(alerts, "os", SimpleNamespace(name="nt", environ={"SystemRoot": "C:/Windows"}))
    monkeypatch.setattr(alerts.subprocess, "run", fake)
    monkeypatch.setattr(alerts.subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    assert alerts.windows("synthetic only") == "windows-api"


def test_handoff_is_current_and_minimal(pilot):
    from intent_job_agent.workbench_report import handoff, report
    from intent_job_agent.workbench_review import save
    from intent_job_agent.workbench_web import snapshot

    source, state = pilot
    wb.sync(*pilot)
    assert not handoff(state)
    assert report(state)["review_p95_seconds"] is None
    card = snapshot(state)["cards"][0]
    request = dict(
        post=card["post"],
        version=card["version"],
        expected=0,
        stamp=card["stamp"],
        action="prepare",
        note="private note",
        priority="high",
        refs=["project-01"],
        seconds=15,
        audit="missed",
    )
    save(state, request)
    assert handoff(state) == [dict(post=card["post"], version="1", priority="high", refs=["project-01"])]
    from intent_job_agent.workbench_prep import packet

    with closing(wb.private(state, False)) as db, db:
        db.execute("INSERT INTO evidence(post,version,fingerprint) VALUES('archived','v','obsolete')")
    archived = packet(state, card["post"], card["version"])
    assert archived["description"] == "Job description."
    assert archived["refs"] == ["project-01"]
    assert "private note" not in str(archived)
    stats = report(state)
    assert stats["review_p95_seconds"] == 15 and stats["audit"] == {"missed": 1}
    assert not stats["shadow_ready"]
    with closing(sqlite3.connect(source)) as db, db:
        observe(db, card["post"], 2, state="missing")
    assert not handoff(state)
    assert packet(state, card["post"], card["version"]) is None


def test_complete_days_not_one_pulse(pilot):
    from datetime import datetime, timedelta

    from intent_job_agent.workbench_report import report

    wb.sync(*pilot)
    start = datetime.fromisoformat("2024-12-12T16:00:00+00:00")
    with closing(wb.private(pilot[1], False)) as db, db:
        for i in range(3):
            db.executemany(
                "insert into pulses values(?,'ok',0,0)",
                (((start + timedelta(days=i, minutes=m)).isoformat(),) for m in range(720)),
            )
    end = start + timedelta(days=2, hours=12)
    assert report(pilot[1], now=end)["shadow_ready"]
    assert not report(pilot[1], now=end + timedelta(days=1))["shadow_ready"]
    with closing(wb.private(pilot[1], False)) as db, db:
        db.execute("update pulses set condition='waiting'")
    waiting = report(pilot[1], now=end)
    assert not waiting["shadow_ready"] and len(waiting["online_days"]) == 3
    with closing(wb.private(pilot[1], False)) as db, db:
        db.execute("update pulses set condition='ok'")
        db.execute("update pulses set condition='degraded' where at=?", (start.isoformat(),))
    assert not report(pilot[1], now=end)["shadow_ready"]
    with closing(wb.private(pilot[1], False)) as db, db:
        db.execute("update pulses set condition='ok'")
    with closing(wb.private(pilot[1], False)) as db, db:
        db.execute("delete from pulses where at like '2024-12-13T19:%'")
    assert not report(pilot[1], now=end)["shadow_ready"]


@pytest.mark.parametrize("location", ["London", "Remote", "Toronto", "Belgrade", "Seoul, South Korea"])
def test_no_us_signal_does_not_alert(location):
    from intent_job_agent.domain import Job
    from intent_job_agent.workbench_evidence import EligibilityFacts, screen

    role = Job(id="test", title="AI Engineer Intern", location=location, tags=[])
    assert screen(role, EligibilityFacts())[0] == "location_review"
    for place in ["Chicago, IL", "Mountain View, California", "Washington, D.C.", "USA"]:
        assert screen(role.model_copy(update={"location": place}), EligibilityFacts())[0] == "review"


@pytest.mark.parametrize("with_cache", [False, True])
def test_review_attachment_http(pilot, monkeypatch, with_cache):
    import hashlib
    import threading

    import httpx

    from intent_job_agent import resume_draft
    from intent_job_agent.workbench_web import server

    cache = None
    if with_cache:
        from intent_job_agent import application_review
        from intent_job_agent.discovery import stable_job_id
        from intent_job_agent.domain import Job
        from intent_job_agent.store import Store

        from .conftest import settings

        cache = pilot[0].with_name("agent.sqlite")
        post = stable_job_id("greenhouse", "x:12")
        with closing(sqlite3.connect(pilot[0])) as db, db:
            observe(db, post, 2)
            data = json.loads(db.execute("SELECT data FROM job_versions WHERE post_id=?", (post,)).fetchone()[0])
            job = Job(**(data | dict(source="greenhouse", url="https://jobs.example.org/x/12", tags=[])))
            db.execute("UPDATE job_versions SET data=? WHERE post_id=?", (job.model_dump_json(), post))
            db.execute("UPDATE job_observations SET url=?,job_id='group' WHERE post_id=?", (job.url, post))
            db.execute("UPDATE discovery_sources SET provider='greenhouse' WHERE scope=?", (post,))
        form = dict(
            id=12,
            ai_disclaimer="Synthetic notice",
            questions=[
                dict(
                    label="<img> Synthetic question",
                    required=True,
                    fields=[dict(name="demo", type="select", values=[dict(label="Choice A")])],
                ),
                dict(label="Optional sample", required=False, fields=[dict(name="other", type="input_text")]),
            ],
        )
        store = Store(cache, settings())
        with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=form))) as mock:
            application_review.prepare(store, job, mock, 2, False)
        store.db.close()
    else:
        with closing(sqlite3.connect(pilot[0])) as db, db:
            db.execute("UPDATE job_versions SET data=json_set(data,'$.tags',json_array())")
    wb.sync(*pilot)
    state = pilot[1]
    folder = state / "resume"
    folder.mkdir()

    def item(name, text):
        (folder / name).write_bytes(text.encode())
        return dict(file=name, sha256=hashlib.sha256(text.encode()).hexdigest())

    lib = dict(
        tracks={"demo": ["description"]},
        summaries={"demo": "Synthetic"},
        templates={"demo": item("t.tex", "@@SUMMARY@@\r\n@@PROJECTS@@")},
        projects={"p": dict(source="test", terms=["description"], **item("p.tex", "Synthetic"))},
    )
    digest = item("library.json", json.dumps(lib))["sha256"]
    monkeypatch.setattr(resume_draft, "compile_pdf", lambda path: (path / "resume.pdf").write_bytes(b"synthetic"))
    if with_cache:
        from intent_job_agent.network_experience import ACTIVE

        with pytest.raises(ValueError):
            server(state, review=True, resume_digest=digest, application_cache=cache, public_questions=True)
        original_fetch = application_review.fetch
        requests = []

        def fake_fetch(candidate, client, timeout):
            assert ACTIVE.get() is not None

            def respond(req):
                requests.append(req)
                assert (
                    req.method == "GET"
                    and str(req.url) == "https://boards-api.greenhouse.io/v1/boards/x/jobs/12?questions=true"
                )
                return httpx.Response(200, json=form)

            with httpx.Client(transport=httpx.MockTransport(respond)) as mock:
                return original_fetch(candidate, mock, timeout)

        with (
            monkeypatch.context() as changes,
            server(state, review=True, resume_digest=digest, public_questions=True) as preview,
        ):
            changes.setattr(application_review, "fetch", fake_fetch)
            threading.Thread(target=preview.serve_forever, daemon=True).start()
            url = f"http://127.0.0.1:{preview.server_port}"
            try:
                with httpx.Client(base_url=url, trust_env=False) as cli:
                    feed = cli.get("/feed").json()
                    assert feed["public_questions"]
                    endpoint = "/application-fetch"
                    assert cli.post(endpoint, json={}).status_code == 403
                    cli.headers.update({"Origin": url, "X-Inbox": feed["token"]})
                    card = feed["cards"][0]
                    ids = dict(post=card["post"], version=card["version"])
                    from intent_job_agent.workbench_review import save

                    r = dict(
                        **ids, action="prepare", expected=0, priority="normal", note="", refs=[], stamp=card["stamp"]
                    )
                    seq = save(state, r)["seq"]
                    t = cli.post("/draft", json=ids).json()["ticket"]
                    data = dict(**ids, ticket=t)
                    assert cli.post("/reopen", json=dict(ids, expected=seq + 1)).status_code == 409
                    assert cli.post(endpoint, json=data | dict(url="https://invalid.example")).status_code == 409
                    assert cli.post("/application-check", json=data).status_code == 409 and not requests
                    assert cli.post(endpoint, json=data).status_code == 200
                    assert cli.post("/application-check", json=data).json()["version"] == 1
                    assert len(requests) == 1
                    before = cli.post("/application-check", json=data).json()
                    flag = dict(
                        **data,
                        snapshot=before["snapshot"],
                        question=before["questions"][0]["key"],
                        expected=0,
                        flag=True,
                    )
                    flagged = cli.post("/application-follow-up", json=flag).json()
                    assert flagged["questions"][0]["follow_up"][0]["flag"]
                    from intent_job_agent.workspace import MARKER

                    marker = state.parent / MARKER
                    marker.write_text("{}")
                    try:
                        assert cli.post(endpoint, json=data).status_code == 409 and len(requests) == 1
                    finally:
                        marker.unlink()
                    for field, value in (
                        ("title", "Other"),
                        ("absolute_url", "https://job-boards.greenhouse.io/other/jobs/99"),
                    ):
                        with monkeypatch.context() as bad:
                            bad.setitem(form, field, value)
                            assert cli.post(endpoint, json=data).status_code == 409
                    with monkeypatch.context() as bad:
                        bad.setitem(form["questions"][0], "label", "Changed")

                        def fail(*args):
                            raise ValueError("Failed packet verification")

                        bad.setattr(application_review, "_packet", fail)
                        assert cli.post(endpoint, json=data).status_code == 409
                    assert cli.post("/application-check", json=data).json() == flagged
                    count = len(requests)
                    review_url = "/application-decision"
                    decision = {k: v for k, v in flag.items() if k != "flag"}
                    decision["disposition"] = "ready_for_manual_entry"
                    for patch in (
                        dict(expected=False),
                        dict(snapshot="other"),
                        dict(question="bogus"),
                        dict(answer="bad"),
                        dict(disposition="skip_optional"),
                        dict(disposition="approve"),
                    ):
                        assert cli.post(review_url, json=decision | patch).status_code == 409
                    ready = cli.post(review_url, json=decision)
                    assert ready.status_code == 200
                    assert ready.json()["pending_required"] == 0
                    assert ready.json()["questions"][0]["follow_up"] == flagged["questions"][0]["follow_up"]
                    assert cli.post(review_url, json=decision).status_code == 409
                    assert cli.post(review_url, json=dict(decision, expected=1)).status_code == 409
                    stale = dict(decision, disposition="needs_review")
                    assert cli.post(review_url, json=stale).status_code == 409
                    undo = dict(decision, expected=1, disposition="needs_review")
                    assert cli.post(review_url, json=undo).json()["pending_required"] == 1
                    optional = dict(decision, question=before["questions"][1]["key"], disposition="skip_optional")
                    assert cli.post(review_url, json=optional).status_code == 200
                    restored = cli.post("/application-check", json=data).json()
                    assert [e["disposition"] for e in restored["questions"][0]["decisions"]] == [
                        "ready_for_manual_entry",
                        "needs_review",
                    ]
                    assert restored["questions"][1]["disposition"] == "skip_optional"
                    from playwright.sync_api import sync_playwright

                    with sync_playwright() as pw:
                        browser = pw.chromium.launch()
                        page = browser.new_page()
                        page.set_default_timeout(8000)
                        page.goto(url)
                        page.select_option("#queue", "prepare")
                        page.get_by_text("生成定制简历", exact=False).click()
                        page.get_by_text("复核并下载待审 PDF", exact=False).wait_for()
                        total = len(list(state.glob("drafts/*/*/resume.pdf")))
                        page.reload()
                        page.select_option("#queue", "prepare")
                        page.get_by_text("继续上次申请", exact=True).click()
                        page.get_by_text("复核并下载待审 PDF", exact=False).wait_for()
                        previous = set(state.glob("drafts/*/*/resume.pdf"))
                        page.get_by_text("生成定制简历", exact=False).click()
                        page.get_by_text("复核并下载待审 PDF", exact=False).wait_for()
                        (newest,) = set(state.glob("drafts/*/*/resume.pdf")) - previous
                        newest.write_bytes(b"damaged")
                        page.get_by_text("继续上次申请", exact=True).click()
                        page.get_by_text("所选归档无法核验", exact=False).wait_for()
                        assert page.get_by_text("复核并下载待审 PDF", exact=False).count() == 0
                        page.get_by_text("核验归档 " + t.split(".")[0], exact=True).click()
                        page.get_by_text("复核并下载待审 PDF", exact=False).wait_for()
                        total += 1
                        assert len(list(state.glob("drafts/*/*/resume.pdf"))) == total
                        page.get_by_text("核对本机申请题与附件").click()
                        page.get_by_text("只看必填待核", exact=True).click()
                        page.get_by_text("<img> Synthetic question", exact=False).click()
                        assert not page.get_by_text("跳过此选填题", exact=True).count()
                        page.get_by_text("已核对，可手填", exact=True).click()
                        page.get_by_text("当前快照没有待核必填题", exact=True).wait_for()
                        page.get_by_text("查看全部", exact=True).click()
                        page.get_by_text("<img> Synthetic question", exact=False).click()
                        page.get_by_text("恢复待核对", exact=True).first.click()
                        page.get_by_text("必填待核 1", exact=False).wait_for()
                        assert len(cli.post("/application-check", json=data).json()["questions"][0]["decisions"]) == 4
                        assert len(requests) == count
                        with monkeypatch.context() as changed:
                            changed.setitem(form["questions"][0], "label", "Changed requirement")
                            refreshed = cli.post(endpoint, json=data).json()
                            delta = refreshed["changes"]
                            assert delta["previous"] == 1
                            assert [q["label"] for q in delta["before"]] == ["<img> Synthetic question"]
                            assert [q["label"] for q in delta["after"]] == ["Changed requirement"]
                            assert "disposition" not in delta["before"][0]
                            assert cli.post("/application-check", json=data).json() == refreshed
                            assert refreshed["version"] == 2
                            assert all(not q["decisions"] for q in refreshed["questions"])
                            assert cli.post(review_url, json=dict(decision, expected=4)).status_code == 409
                        count = len(requests)
                        page.get_by_text("核对本机申请题与附件").click()
                        page.get_by_text("与第 1 版对比", exact=False).click()
                        page.get_by_text("旧版 · questions · 必填 · <img> Synthetic question", exact=True).wait_for()
                        assert not page.locator("img").count()
                        assert len(requests) == count
                        browser.close()
                    with closing(sqlite3.connect(state / "workbench.sqlite")) as db, db:
                        old = json.loads(db.execute("SELECT data FROM application_forms WHERE version=1").fetchone()[0])
                        latest = json.loads(
                            db.execute("SELECT data FROM application_forms WHERE version=2").fetchone()[0]
                        )
                        latest["questions"][0]["fields"][0]["internal_note"] = "Synthetic private note"
                        db.execute("UPDATE application_forms SET data=? WHERE version=2", (json.dumps(latest),))
                    current_limited = cli.post("/application-check", json=data).json()
                    assert current_limited["changes"]["incomplete"] and "Synthetic private note" not in json.dumps(
                        current_limited
                    )
                    with closing(sqlite3.connect(state / "workbench.sqlite")) as db, db:
                        del latest["questions"][0]["fields"][0]["internal_note"]
                        db.execute("UPDATE application_forms SET data=? WHERE version=2", (json.dumps(latest),))
                        old["questions"][0]["description"] = "Hidden detail"
                        db.execute("UPDATE application_forms SET data=? WHERE version=1", (json.dumps(old),))
                    limited = cli.post("/application-check", json=data).json()
                    assert limited["changes"]["incomplete"] and "Hidden detail" not in json.dumps(limited)
                    assert limited["snapshot"] == refreshed["snapshot"]
                    with closing(sqlite3.connect(state / "workbench.sqlite")) as db, db:
                        db.execute("UPDATE application_forms SET data=CAST(X'80' AS TEXT) WHERE version=1")
                    assert cli.post("/application-check", json=data).json()["changes"] == {"unavailable": True}
                    with closing(sqlite3.connect(state / "workbench.sqlite")) as db, db:
                        old.update(title="Other role", company="Different")
                        db.execute("UPDATE application_forms SET data=? WHERE version=1", (json.dumps(old),))
                    unavailable = cli.post("/application-check", json=data).json()
                    assert unavailable["changes"] == {"unavailable": True}
                    assert unavailable["snapshot"] == refreshed["snapshot"]
                    fresh_decision = dict(
                        decision, snapshot=refreshed["snapshot"], question=refreshed["questions"][0]["key"], expected=0
                    )
                    initial_seq = save(state, r | dict(expected=seq, action="later"))["seq"]
                    assert cli.post(endpoint, json=data).status_code == 409 and len(requests) == count
                    assert cli.post(review_url, json=fresh_decision).status_code == 409
            finally:
                preview.shutdown()
    with server(state, review=True, resume_digest=digest, application_cache=cache) as http:
        threading.Thread(target=http.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{http.server_port}"
        try:
            with httpx.Client(base_url=url, trust_env=False) as client:
                feed = client.get("/feed").json()
                card = feed["cards"][0]
                ids = dict(post=card["post"], version=card["version"])
                if with_cache:
                    assert card["post"] == post
                assert client.post("/application-check", json=ids).status_code == 403
                assert client.post("/attachment", json=ids).status_code == 403
                client.headers.update({"X-Inbox": feed["token"], "Origin": url})

                assert client.post("/application-decision", json=ids).status_code == 403

                def change(action, expected):
                    req = dict(
                        **ids,
                        action=action,
                        expected=(initial_seq if with_cache and expected == 0 else expected),
                        priority="normal",
                        note="",
                        refs=[],
                        stamp=card["stamp"],
                    )
                    return client.post("/review", json=req).raise_for_status().json()["seq"]

                seq = change("prepare", 0)
                draft = client.post("/draft", json=ids).raise_for_status().json()
                assert "pdf" not in draft
                attachment = dict(**ids, ticket=draft["ticket"])
                from intent_job_agent import rehearsal
                from intent_job_agent.domain import InvariantError

                def rehearsed(key):
                    ticket = resume_draft.reopen(state, **ids, digest=digest, secret=key, expected=seq)["ticket"]
                    return rehearsal.review(state, dict(**ids, ticket=ticket), digest, key)

                if with_cache:
                    verified = rehearsed(b"synthetic")
                    assert verified["status"] == "awaiting_user" and verified == rehearsed(b"next-session")
                else:
                    with pytest.raises(InvariantError):
                        rehearsed(b"synthetic")
                assert client.post("/attachment", json=attachment).status_code == 200
                check = client.post("/application-check", json=attachment)
                if with_cache:
                    assert check.status_code == 200
                    assert check.json()["pending_required"] == 1 and "pdf" not in check.json()
                    assert client.post("/application-check", json=attachment | {"path": "x"}).status_code == 409
                    before = cache.read_bytes()
                    view = check.json()
                    key = view["questions"][0]["key"]
                    flag = dict(**attachment, snapshot=view["snapshot"], question=key, expected=0, flag=True)
                    endpoint = "/application-follow-up"
                    for invalid in (
                        {"expected": False},
                        {"flag": 1},
                        {"question": "fake"},
                        {"snapshot": "stale"},
                        {"answer": "yes"},
                    ):
                        assert client.post(endpoint, json=flag | invalid).status_code == 409
                    read_count = 0
                    original_summary = application_review.cached_summary

                    def changed_during_check(*args):
                        nonlocal read_count
                        read_count += 1
                        value = original_summary(*args)
                        return value if read_count < 3 else value | dict(version=999)

                    with monkeypatch.context() as changes:
                        changes.setattr(application_review, "cached_summary", changed_during_check)
                        assert client.post(endpoint, json=flag).status_code == 409
                    assert client.post(endpoint, json=flag).status_code == 200
                    assert client.post(endpoint, json=flag).status_code == 409
                    assert client.post(endpoint, json=flag | dict(expected=1)).status_code == 409
                    reopened = client.post("/application-check", json=attachment).json()
                    assert reopened["pending_required"] == 1
                    assert reopened["questions"][0]["follow_up"][-1]["flag"] is True
                    assert cache.read_bytes() == before
                    from pathlib import Path

                    pdf = Path(draft["archive"]) / "resume.pdf"
                    pdf.write_bytes(b"other")
                    assert client.post("/application-check", json=attachment).status_code == 409
                    pdf.write_bytes(b"synthetic")
                    original = application_review.cached_summary

                    def replaced(*args):
                        result = original(*args)
                        pdf.write_bytes(b"changed during read")
                        return result

                    with monkeypatch.context() as changes:
                        changes.setattr(application_review, "cached_summary", replaced)
                        assert client.post("/application-check", json=attachment).status_code == 409
                    pdf.write_bytes(b"synthetic")
                else:
                    assert check.status_code == 403
                from playwright.sync_api import sync_playwright

                with sync_playwright() as pw:
                    browser = pw.chromium.launch()
                    page = browser.new_page()
                    page.set_default_timeout(6000)
                    page.goto(url)
                    page.select_option("#queue", "prepare")
                    page.get_by_text("生成定制简历", exact=False).click()
                    button = page.get_by_text("复核并下载待审 PDF", exact=False)
                    with page.expect_download() as pending:
                        button.click()
                    assert pending.value.path().read_bytes() == b"synthetic"
                    demo = page.get_by_role("button", name="本机演练 · 打开或继续")
                    if with_cache:
                        with httpx.Client(base_url=url, trust_env=False) as anonymous:
                            assert anonymous.post("/rehearsal", json=attachment).status_code == 403
                        for extra in ({"url": "https://invalid.example"}, {"path": "file"}, {"submit": True}):
                            assert client.post("/rehearsal", json=attachment | extra).status_code == 409
                        activity = []
                        page.on("request", lambda req: activity.append(req.url))
                        demo.evaluate("(b)=>{b.click();b.click()}")
                        report = page.get_by_label("本机演练复核报告")
                        report.get_by_text("模拟回读通过 5 项 · 本人待核 3 项", exact=True).wait_for(timeout=30000)
                        assert activity.count(url + "/rehearsal") == 1
                        assert all(link.startswith(url + "/") for link in activity)
                        assert "外发 0 · 提交 0" in report.inner_text()
                        assert "签证担保" in report.inner_text()
                        number = report.inner_text()
                        page.reload()
                        page.select_option("#queue", "prepare")
                        page.get_by_text("继续上次申请", exact=True).click()
                        demo.click()
                        report.get_by_text("模拟回读通过 5 项 · 本人待核 3 项", exact=True).wait_for()
                        assert report.inner_text() == number
                        with closing(wb.private(state, False)) as db, db:
                            db.execute("UPDATE rehearsals SET report=NULL WHERE status='awaiting_user'")
                        with page.expect_response(lambda resp: resp.url == url + "/rehearsal") as failed:
                            demo.click()
                        assert failed.value.status == 409
                        report.get_by_text("演练未通过", exact=False).wait_for()
                        assert "模拟回读通过" not in report.inner_text() and button.is_enabled()
                        review = page.get_by_text("核对本机申请题与附件")
                        review.click()
                        page.get_by_text("<img> Synthetic question", exact=False).click()
                        page.get_by_text("Choice A", exact=False).wait_for()
                        assert not page.locator("img").count()
                        traffic = []
                        page.on("request", lambda req: traffic.append(req.url))
                        page.get_by_text("雇主声明与其他资料", exact=True).click()
                        notice = page.get_by_text("Synthetic notice", exact=False)
                        notice.wait_for()
                        page.get_by_text("展开当前题目", exact=True).click()
                        assert page.get_by_text("Choice A", exact=True).is_visible()
                        assert page.get_by_text("other · input_text", exact=True).is_visible()
                        page.get_by_text("收起当前题目", exact=True).click()
                        assert not page.get_by_text("other · input_text", exact=True).is_visible()
                        page.get_by_text("只看必填待核", exact=True).click()
                        assert not page.get_by_text("Optional sample", exact=False).count()
                        page.get_by_text("展开当前题目", exact=True).click()
                        assert page.get_by_text("Choice A", exact=True).is_visible()
                        page.get_by_text("收起当前题目", exact=True).click()
                        assert not page.get_by_text("Choice A", exact=True).is_visible()
                        page.get_by_text("查看全部", exact=True).click()
                        assert page.get_by_text("Optional sample", exact=False).is_visible()
                        page.get_by_text("只看跟进", exact=True).click()
                        page.get_by_text("查看全部", exact=True).wait_for()
                        assert notice.is_visible()
                        assert set(traffic) <= {url + "/health", url + "/monitor"}
                        assert not page.get_by_text("Optional sample", exact=False).count()
                        page.get_by_text("<img> Synthetic question", exact=False).click()
                        page.get_by_text("取消跟进", exact=True).click()
                        page.get_by_text("本人跟进 0", exact=False).first.wait_for()
                        page.get_by_text("暂无跟进项", exact=True).wait_for()
                        assert not page.get_by_text("<img> Synthetic question", exact=False).is_visible()
                        latest = client.post("/application-check", json=attachment).json()
                        assert [e["flag"] for e in latest["questions"][0]["follow_up"]] == [True, False]
                        assert latest["pending_required"] == 1 and cache.read_bytes() == before
                        marker = flag | dict(expected=2)
                        fresh = client.post("/draft", json=ids).json()
                        again = client.post("/application-check", json=attachment | dict(ticket=fresh["ticket"])).json()
                        assert len(again["questions"][0]["follow_up"]) == 2
                        store = Store(cache, settings())
                        try:
                            application_review.revise(store, job.id, 1, key, "ready_for_manual_entry", 0)
                            assert client.post(endpoint, json=marker).status_code == 409
                            updated = client.post("/application-check", json=attachment).json()
                            assert updated["questions"][0]["follow_up"] == []
                            review.click()
                            page.get_by_text("必填待核 0", exact=False).wait_for()
                            page.get_by_text("只看必填待核", exact=True).click()
                            page.get_by_text("当前快照没有待核必填题", exact=True).wait_for()
                            assert not page.get_by_text("<img> Synthetic question", exact=False).count()
                            assert not page.get_by_text("展开当前题目", exact=True).count()
                            marker.update(snapshot=updated["snapshot"], expected=0)
                            form["questions"][0]["label"] = "New question"
                            with httpx.Client(
                                transport=httpx.MockTransport(lambda _: httpx.Response(200, json=form))
                            ) as mock:
                                application_review.prepare(store, job, mock, 2, True)
                            assert client.post(endpoint, json=marker).status_code == 409
                            current = client.post("/application-check", json=attachment).json()
                            assert current["version"] == 2 and current["questions"][0]["follow_up"] == []
                        finally:
                            store.db.close()
                    else:
                        assert demo.count() == 0
                        assert client.post("/rehearsal", json=attachment).status_code == 409
                    seq = change("later", seq)
                    assert client.post("/rehearsal", json=attachment).status_code == 409
                    assert client.post("/attachment", json=attachment).status_code == 409
                    change("prepare", seq)
                    assert client.post("/attachment", json=attachment).status_code == 409
                    if with_cache:
                        assert client.post("/application-check", json=attachment).status_code == 409
                        assert client.post(endpoint, json=flag | dict(expected=2)).status_code == 409
                        review.click()
                        page.get_by_text("无法联合核对", exact=False).wait_for()
                        assert not page.get_by_text("<img> Synthetic question", exact=False).count()
                    button.click()
                    page.get_by_text("附件复核失败", exact=False).first.wait_for()
                    browser.close()
        finally:
            http.shutdown()


def test_question_comparison():
    from intent_job_agent.application_review import visible_changes

    q = dict(
        key="questions.1",
        group="questions",
        label="Synthetic",
        required=True,
        fields=[dict(name="x", type="text", values=[])],
    )
    other = dict(q, label="Second")
    old = dict(questions=[q, other, q], notices={}, omitted=False, version=1)
    new = dict(old, questions=[other, dict(q, key="questions.2", revision=2), q])
    assert visible_changes(old, new)["before"] == visible_changes(old, new)["after"] == []
    modified = dict(q, required=False)
    new.update(questions=[modified, other, q], notices={"ai_disclaimer": "new"}, omitted=True)
    diff = visible_changes(old, new)
    assert diff["notices_changed"] and diff["incomplete"]
    assert len(diff["before"]) == len(diff["after"]) == 1
    assert diff["before"][0]["required"] and not diff["after"][0]["required"]
    modified.update(required=True, fields=[dict(name="x", type="text", values=[dict(label="New")])])
    assert len(visible_changes(old, new)["after"]) == 1
