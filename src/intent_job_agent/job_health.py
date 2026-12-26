"""Read-only pilot sampler. No network, dispatch, or conversation access."""

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from .development import read, render, stamp
from .development_sample import replace
from .workbench import connect, private
from .workbench_alerts import PACIFIC, POLICY


def age(raw, now):
    point = datetime.fromisoformat(raw)
    if point.tzinfo is None or point > now:
        raise ValueError
    return now - point, stamp(int(point.timestamp()))


def status(src, state, now, policy):
    with closing(connect(src, True)) as d, closing(private(state)) as w:
        d.execute("BEGIN")
        w.execute("BEGIN")
        if w.execute("SELECT value FROM meta WHERE key='origin'").fetchone()[0] != str(src.resolve()):
            raise ValueError
        sources = d.execute("SELECT scope,last_complete_run,last_complete_at FROM discovery_sources").fetchall()
        slots = d.execute("SELECT slot,state,report FROM discovery_ticks ORDER BY slot DESC LIMIT 1").fetchone()
        pulse = w.execute("SELECT at,condition FROM pulses ORDER BY at DESC LIMIT 1").fetchone()
        progress = dict(w.execute("SELECT scope,run FROM progress"))
        pending = w.execute("SELECT count(*) FROM outbox WHERE status='proposed'").fetchone()[0]
        attempts, accepted = w.execute(
            "SELECT count(*),count(CASE WHEN status='accepted' THEN 1 END) FROM attempts"
        ).fetchone()
    if not sources or not slots:
        raise ValueError
    intervals = json.loads(slots[2] or "{}").get("intervals", {})
    if not isinstance(intervals, dict) or progress.keys() - {row[0] for row in sources}:
        raise ValueError
    lag = overdue = unknown = 0
    dates = []
    opening = now.astimezone(PACIFIC).replace(hour=8, minute=0, second=0, microsecond=0)
    cutoff = min(now, opening.replace(hour=20))
    for key, run, completed in sources:
        current = progress.get(key, 0)
        if (
            type(current) is not int
            or current < 0
            or (run is not None and (type(run) is not int or run < 1))
            or current > (run or 0)
            or bool(run) != bool(completed)
        ):
            raise ValueError
        lag += int(not run or current != run)
        if not completed:
            unknown += 1
            continue
        dates.append(age(completed, now))
        period = intervals.get(key)
        if type(period) is not int or period <= 0:
            unknown += 1
        elif cutoff >= opening:
            last_time = datetime.fromisoformat(completed)
            grace = timedelta(minutes=policy["stale_minutes"])
            if (last_time < opening and now >= opening + grace) or (
                last_time >= opening and cutoff - last_time > timedelta(minutes=period) + grace
            ):
                overdue += 1
    last = min(dates)[1] if dates else "暂无"
    delay, at = age(slots[0], now)
    local = now.astimezone(PACIFIC)
    result = {
        "success": "成功",
        "partial": "部分成功",
        "running": "进行中",
        "failed": "失败",
        "not_due": "无到期来源",
    }.get(slots[1], "未知")
    if not 8 <= local.hour < 20:
        result += " · 窗口外"
    elif local.hour >= 9 and (
        delay > timedelta(minutes=policy["stale_minutes"])
        or not dates
        or min(dates)[0] > timedelta(minutes=policy["stale_minutes"])
    ):
        result = "采集过期"
    elif local.hour == 8 and (datetime.fromisoformat(slots[0]) < opening or not dates or min(dates)[0] > now - opening):
        result = "等待今日采集"
    heartbeat = "无心跳"
    if pulse:
        elapsed, when = age(pulse[0], now)
        label = {"ok": "正常", "outside": "窗口外", "waiting": "等待", "gap": "缺口", "degraded": "异常"}.get(
            pulse[1], "未知"
        )
        if elapsed > timedelta(minutes=policy["health_pulse_minutes"]):
            label = "心跳过期"
        heartbeat = f"{when} · {label}"
    return (
        f"最近采集时隙 {at} · {result}\n最近来源完成 {last}\n工作台心跳 {heartbeat}\n"
        f"来源超时 {overdue} · 时效未知 {unknown}\n"
        f"同步落后 {lag}/{len(sources)} 个来源\n通知候选 {pending} · 累计尝试 {attempts}"
        f" · 通道受理 {accepted}（不代表已读）"
    )


def report(src, state, development, now):
    policy = yaml.safe_load(POLICY.read_text(encoding="utf8"))
    sampled = int(now.timestamp())
    end = sampled + 60 * policy["development"]["expiry_minutes"]
    try:
        info = status(src, state, now, policy)
    except (AttributeError, RecursionError, OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
        info = "数据不可用，请检查本机采集和工作台"
    return f"求职运行 · 太平洋时间\n采样 {stamp(sampled)}\n过期 {stamp(end)}\n\n{info}\n\n" + render(
        read(development), sampled
    )


def main():
    parser = argparse.ArgumentParser()
    for field in ("source", "state", "folder", "development"):
        parser.add_argument("--" + field, type=Path, required=field != "development")
    args = parser.parse_args()
    if not args.folder.is_dir() or args.folder.is_symlink():
        parser.error("Select an existing private folder")
    output = args.folder / "JobHealth.txt"
    if output.is_symlink() or output.resolve() in {
        path.resolve() for path in (args.source, args.state / "workbench.sqlite", args.development) if path
    }:
        parser.error("Output conflicts with an input")
    replace(
        args.folder / "JobHealth.txt", "\ufeff" + report(args.source, args.state, args.development, datetime.now(UTC))
    )


if __name__ == "__main__":
    main()
