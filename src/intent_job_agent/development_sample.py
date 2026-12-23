"""Opt-in Windows sampler. Only query scheduler metadata and the local quota reader."""

import json
import os
import re
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

from .development import build, read, render

TASKS = r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$rows=@(Get-ScheduledTask -TaskPath '\' | Where-Object {
    $_.TaskName -match '^TechJobCrackerAgent-Local-launch-[0-9]{10}$' -and $_.Actions.Count -eq 1
} | ForEach-Object {
    $info=Get-ScheduledTaskInfo -InputObject $_
    $at=if ($info.NextRunTime) {([datetimeoffset]$info.NextRunTime).ToUnixTimeSeconds()}
    $last=if ($info.LastRunTime) {([datetimeoffset]$info.LastRunTime).ToUnixTimeSeconds()}
    [pscustomobject]@{name=$_.TaskName;enabled=$_.Settings.Enabled;state=$_.State.ToString()
        exe=$_.Actions[0].Execute;args=$_.Actions[0].Arguments;at=$at;last=$last}
})
ConvertTo-Json -Compress -InputObject $rows
"""


def select(rows, exe, launcher):
    tasks = []
    for row in rows:
        match = re.fullmatch(r"TechJobCrackerAgent-Local-launch-([0-9]{10})", row["name"])
        if not match or not row["enabled"] or row["exe"] != exe:
            continue
        if row["args"] != f'-X utf8 "{launcher}" launch --at {match[1]}':
            continue
        if row["state"] not in ("Running", "Ready"):
            return None
        running = row["state"] == "Running"
        if running and not row["last"]:
            return None
        tasks.append(dict(start=row["last"], running=running, next=row["at"]))
    return tasks


def window(data):
    if not isinstance(data, dict) or data.get("status") != "ok":
        return None
    rows = [r for r in data.get("five_hour_windows", []) if r["bucket"] == "codex"]
    if len(rows) != 1:
        return None
    row = rows[0]
    reset = datetime.fromisoformat(row["reset_pacific"])
    if reset.tzinfo is None:
        return None
    return dict(bucket="codex", remaining=row["remaining"], reset=int(reset.timestamp()))


def replace(path, text):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
        file.write(text.encode("utf8"))
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def publish(folder, phone, data, now):
    replace(folder / "development.json", json.dumps(data))
    replace(phone, "\ufeff" + render(data, now))


def query(cmd, parse):
    try:
        raw = subprocess.check_output(
            cmd, stderr=subprocess.DEVNULL, timeout=35, creationflags=subprocess.CREATE_NO_WINDOW
        )
        return parse(json.loads(raw))
    except (OSError, ValueError, TypeError, KeyError, OverflowError, subprocess.SubprocessError):
        return None


def sample(folder, phone, python, quota_reader, client):
    quota = query([python, "-X", "utf8", quota_reader, client], window)
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    tasks = query(
        [shell, "-NoProfile", "-NonInteractive", "-Command", TASKS],
        lambda rows: select(rows, str(python.with_name("pythonw.exe")), folder / "resume.py"),
    )
    progress = read(folder / "milestone.json")
    now = int(time.time())
    publish(folder, phone, build(progress, quota, tasks, now), now)
