"""Project development telemetry. Only closed fields can reach either renderer."""

import json
import re
import time
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .workbench_alerts import PACIFIC, POLICY

PHASES = {
    "spec": "规格",
    "tests": "测试",
    "code": "实现",
    "audit": "独立审计",
    "ci": "分支检查",
    "release": "发布核验",
    "handoff": "交接",
}
STATES = {
    "running": "正在运行",
    "done": "已完成",
    "paused": "暂停",
    "lost": "失联",
    "unknown": "未知",
    "expired": "过期",
}
CI = {"pending": "检查中", "success": "通过", "failure": "未通过", "unknown": "未知"}
RUNS = "https://github.com/JieHou3/TechJobCrackerAgent/actions/runs/"
Stamp = Annotated[int, Field(ge=1_600_000_000, le=4_102_444_800)]
Count = Annotated[int, Field(ge=0, le=999999)]


def policy():
    return yaml.safe_load(POLICY.read_text(encoding="utf8"))["development"]


class Milestone(BaseModel):
    model_config = ConfigDict(strict=True)
    slice: str = Field(pattern=r"^P[0-9]{1,2}(\.[0-9]{1,2})?[a-z]?$")
    phase: Literal["spec", "tests", "code", "audit", "ci", "release", "handoff"]
    updated: Stamp
    state: Literal["running", "done", "paused"]
    passed: Count | None = None
    failed: Count | None = None
    errors: Count | None = None
    run: int | None = Field(default=None, ge=1, le=999999999999)
    ci: Literal["pending", "success", "failure", "unknown"] = "unknown"


class Window(BaseModel):
    model_config = ConfigDict(strict=True)
    bucket: Literal["codex"]
    remaining: int | None = Field(ge=0, le=100)
    reset: Stamp


class Sample(BaseModel):
    model_config = ConfigDict(strict=True)
    sampled: Stamp
    progress: Milestone | None
    quota: Window | None
    active: Stamp | Literal[0] | None
    wake: Stamp | Literal[0] | None


def schedule(tasks, now):
    """Zero indicates a successful enumeration with no such task. None means uncertain."""
    if tasks is None:
        return None, None
    active = [t["start"] for t in tasks if t["running"]]
    future = [t["next"] for t in tasks if t["next"] and t["next"] > now]

    def unique(values):
        return None if len(values) > 1 else next(iter(values), 0)

    return unique(active), unique(future)


def build(progress, quota, tasks, now):
    try:
        m = Milestone.model_validate(progress)
        if m.updated > now:
            m = None
    except ValidationError:
        m = None
    try:
        q = Window.model_validate(quota)
        if not now < q.reset <= now + 300 * 60 or q.remaining is None:
            q = None
    except ValidationError:
        q = None
    active, wake = schedule(tasks, now)
    # A short launch can start and finish between samples.
    latest = max((t["start"] or 0 for t in tasks or ()), default=0)
    if active and not 1_600_000_000 <= active <= now:
        active = None
    if active is None or (m and latest > m.updated):
        m = None
    return Sample(sampled=now, progress=m, quota=q, active=active, wake=wake).model_dump()


def stamp(value):
    return datetime.fromtimestamp(value, PACIFIC).strftime("%Y-%m-%d %H:%M:%S %Z") if value else "未知"


def rows(data, now):
    cfg = policy()
    try:
        s = Sample.model_validate(data)
        if s.sampled > now:
            raise ValueError
    except ValueError:
        return [("开发状态", "未知"), ("采样", "没有有效快照")]
    expires = s.sampled + 60 * cfg["expiry_minutes"]
    m = s.progress
    if m and (m.updated > s.sampled or (s.active and s.active > m.updated)):
        m = None
    state = "unknown"
    if now >= expires:
        state = "expired"
    elif m and m.state != "running":
        state = m.state
    elif m and s.active is not None:
        state = "running" if s.active and now - m.updated < 60 * cfg["heartbeat_minutes"] else "lost"
    deadline = expires
    if state == "running":
        deadline = min(deadline, m.updated + 60 * cfg["heartbeat_minutes"])
    for event in (s.wake, s.quota.reset if s.quota else None):
        if event and event > now:
            deadline = min(deadline, event)
    result = [("开发状态", STATES[state]), ("采样", stamp(s.sampled)), ("到期后视为过期", stamp(deadline))]
    if m:
        result.extend([("切片", m.slice), ("阶段", PHASES[m.phase]), ("进度更新", stamp(m.updated))])
        counts = [
            f"{n} {label}" for n, label in ((m.passed, "通过"), (m.failed, "失败"), (m.errors, "错误")) if n is not None
        ]
        result.append(("最近测试", " · ".join(counts) or "未知"))
        if m.run:
            result.extend([("分支 CI", CI[m.ci]), ("GitHub", RUNS + str(m.run))])
    q = s.quota
    if state == "expired" or not q or not now < q.reset <= s.sampled + 300 * 60 or q.remaining is None:
        q = None
    wake = "未知"
    if state != "expired" and s.wake is not None:
        if s.wake == 0:
            wake = "无计划"
        elif s.wake > now:
            wake = stamp(s.wake)
    result.extend(
        [
            ("Codex 300 分钟余量", f"{q.remaining}%" if q else "未知"),
            ("额度重置", stamp(q.reset) if q else "未知"),
            ("下次计划唤醒", wake),
        ]
    )
    return result


def render(data, now, *, html=False):
    fields = rows(data, now)
    if not html:
        return "截至采样时  /  太平洋时间\n\n" + "\n\n".join(f"{k}\n{v}" for k, v in fields) + "\n"
    content = []
    for k, v in fields:
        value = escape(v)
        if k == "GitHub" and re.fullmatch(re.escape(RUNS) + r"[0-9]+", v):
            value = f'<a href="{value}" rel="noreferrer">查看检查 #{v.rsplit("/", 1)[1]}</a>'
        content.append(f"<dt>{k}</dt><dd>{value}</dd>")
    return (
        """<!doctype html><html lang="zh"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="60">
<title>开发状态</title><style>
body{background:#f4f6f5;color:#173735;font:16px/1.5 system-ui;margin:0 auto;max-width:38rem;padding:1rem}
a{color:#086358}h1{margin-bottom:0}small,dt{color:#486967}
dl{background:white;border:1px solid #dae6e2;border-radius:1rem;padding:0 1.2rem}
dt{font-size:.85rem;margin-top:1rem}dd{margin:0;padding:.25rem 0 .9rem;overflow-wrap:anywhere;
border-bottom:1px solid #edf1ef}dd:first-of-type{font-size:1.5rem;font-weight:700}
</style><a href="/">← 工作台</a><h1>开发状态</h1><small>太平洋时间 · 只读 · 每分钟刷新</small><dl>"""
        + "".join(content)
        + "</dl></html>"
    )


def read(path: Path | None):
    if path is not None:
        try:
            with path.open(encoding="utf-8-sig") as f:
                return json.loads(f.read(8192))
        except (OSError, ValueError, RecursionError):
            pass
    return None


def page(path):
    return render(read(path), int(time.time()), html=True)
