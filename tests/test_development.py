"""Synthetic development snapshots. No live tasks, accounts or discovery state."""

import json
import threading

import httpx
import pytest
from playwright.sync_api import sync_playwright

from intent_job_agent.development import build, render, schedule
from intent_job_agent.workbench_web import server

NOW = 1800000000
M = dict(slice="P2.9", phase="tests", updated=NOW, state="running", passed=11, failed=1, run=12345678901, ci="pending")
Q = dict(bucket="codex", remaining=21, reset=NOW + 600)
TASK = dict(start=NOW - 60, running=True, next=None)


def show(m=M, q=Q, tasks=(TASK,), now=NOW):
    return render(build(m, q, list(tasks) if tasks is not None else None, NOW), now)


def test_schedule():
    assert schedule([TASK], NOW) == (NOW - 60, 0)
    wake = dict(start=NOW + 500, next=NOW + 500, running=False)
    assert schedule([TASK, wake], NOW) == (NOW - 60, NOW + 500)
    assert schedule([TASK, wake, wake], NOW) == (NOW - 60, None)
    assert schedule([TASK, TASK], NOW) == (None, 0)
    assert schedule(None, NOW) == (None, None)
    assert schedule([dict(wake, next=NOW - 1)], NOW) == (0, 0)


def test_evidence():
    s = show()
    assert all(
        x in s for x in ("正在运行", "P2.9", "11 通过", "1 失败", "21%", "无计划", "PST", "actions/runs/12345678901")
    )
    assert "失联" in show(tasks=[])
    assert "失联" in show(dict(M, updated=NOW - 1800), tasks=[dict(TASK, start=NOW - 1900)])
    assert "已完成" in show(dict(M, state="done"), tasks=[])
    assert "暂停" in show(dict(M, state="paused"))
    assert "未知" in show(tasks=None)
    assert "已完成" not in show(dict(M, state="done", updated=NOW - 90))
    stale = show(now=NOW + 600)
    assert "过期" in stale and "21%" not in stale and "正在运行" not in stale


@pytest.mark.parametrize(
    "q", [{}, None, dict(Q, bucket="other"), dict(Q, remaining=True), dict(Q, reset=NOW - 1), dict(Q, remaining=101)]
)
def test_unknown(q):
    assert "%" not in show(q=q)
    assert "未知" in show(q=q)


def test_privacy():
    bad = "PRIVATE<script>"
    for k in M:
        assert bad not in show(dict(M, **{k: bad}))
    payload = build(dict(M, log=bad), dict(Q, token=bad), [dict(TASK, session=bad)], NOW)
    assert bad not in json.dumps(payload)
    for k in payload:
        assert bad not in render(dict(payload, **{k: bad}), NOW, html=True)


def test_mobile(tmp_path):
    import time

    path = tmp_path / "snapshot.json"
    now = int(time.time())
    data = build(dict(M, updated=now), {}, [dict(TASK, start=now - 5)], now)
    path.write_text(json.dumps(data), encoding="utf8")
    with server(tmp_path, development=path) as http, sync_playwright() as pw:
        threading.Thread(target=http.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{http.server_port}/development"
        try:
            assert httpx.post(url, trust_env=False).status_code == 403
            assert httpx.get(url, headers={"Host": "invalid"}, trust_env=False).status_code == 403
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 320, "height": 650})
            page.goto(url)
            assert "正在运行" in page.inner_text("body")
            assert page.locator("a[href^='https://github.com/']").count() == 1
            assert page.evaluate("document.documentElement.scrollWidth") <= 320
            path.write_text("invalid", encoding="utf8")
            page.reload()
            assert "未知" in page.inner_text("body")
            browser.close()
        finally:
            http.shutdown()


def test_window_and_export(tmp_path):
    from intent_job_agent.development_sample import publish, window

    row = dict(bucket="codex", remaining=37, reset_pacific="2027-01-15T00:10:00-08:00")
    assert window({"status": "ok", "five_hour_windows": [row, row]}) is None
    assert window({"status": "ok", "five_hour_windows": [row]})["remaining"] == 37
    assert window({"status": "ok", "five_hour_windows": [dict(row, bucket="other")]}) is None
    path = tmp_path / "status.txt"
    data = build(dict(M, note="PRIVATE"), Q, [TASK], NOW)
    for _ in range(2):
        publish(tmp_path, path, data, NOW)
        assert path.read_text(encoding="utf-8-sig") == render(data, NOW)
        assert "PRIVATE" not in path.read_text(encoding="utf-8-sig")
        assert json.loads((tmp_path / "development.json").read_text(encoding="utf8")) == data
    assert len(list(tmp_path.iterdir())) == 2


def test_task_selection():
    from intent_job_agent.development_sample import select

    row = dict(
        name="TechJobCrackerAgent-Local-launch-1800000000",
        exe="pythonw.exe",
        args='-X utf8 "resume.py" launch --at 1800000000',
        enabled=True,
        state="Ready",
        at=NOW,
        last=None,
    )
    for bad in [dict(row, enabled=False), dict(row, args="probe"), dict(row, name="other"), dict(row, exe="other")]:
        assert select([bad], "pythonw.exe", "resume.py") == []
    assert schedule(select([row, row], "pythonw.exe", "resume.py"), NOW - 1) == (0, None)
    assert schedule(select([row], "pythonw.exe", "resume.py"), NOW - 1) == (0, NOW)


def test_new_run_supersedes_old_completion():
    done = dict(M, state="done", updated=NOW - 100)
    assert "已完成" not in show(done, tasks=[dict(TASK, running=False)])
    assert "已完成" not in show(done, tasks=[TASK, TASK])
    assert "已完成" not in show(done, tasks=None)
    assert "已完成" in show(done, tasks=[dict(TASK, start=123, running=False)])


def test_mobile_deadlines():
    from intent_job_agent.development import stamp

    assert stamp(NOW + 40) in show(q=dict(Q, reset=NOW + 40)).split("切片")[0]
    assert stamp(NOW + 60) in show(dict(M, updated=NOW - 1440), tasks=[dict(TASK, start=NOW - 1450)]).split("切片")[0]
    assert stamp(NOW + 80) in show(tasks=[dict(TASK, next=NOW + 80)]).split("切片")[0]
    assert "未知" in show(tasks=[dict(TASK, start=-1)])
