"""Opt-in transports. The watcher has no application or feedback capability."""

import argparse
import hashlib
import http.client
import json
import os
import re
import sqlite3
import subprocess
import time
from contextlib import closing, contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from .discovery_lock import collection_lock
from .workbench import connect, private, sync
from .workbench_outbox import attempt, grouping
from .workbench_review import statuses, validate_source

POLICY = Path(__file__).resolve().parents[2] / "configs" / "workbench.yaml"
PACIFIC = ZoneInfo("America/Los_Angeles")


def _api(token, method, payload):
    try:
        with closing(http.client.HTTPSConnection("api.telegram.org", timeout=8)) as client:
            client.request(
                "POST",
                f"/bot{token}/{method}",
                body=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"},
            )
            response = client.getresponse()
            reply = json.loads(response.read(65536))
            if response.status == 200 and reply.get("ok"):
                return reply["result"]
    except (OSError, ValueError, http.client.HTTPException, AttributeError, KeyError):
        pass
    raise OSError("No verified Telegram response")


def telegram(confirm):
    token = os.getenv("TECHJOB_BOT_TOKEN", "")
    chat = os.getenv("TECHJOB_CHAT_ID", "")
    if not re.fullmatch(r"\d+:[a-zA-Z0-9_-]+", token) or not re.fullmatch(r"[1-9]\d{0,18}", chat) or confirm != chat:
        raise ValueError("Private chat confirmation required")
    target = {"chat_id": int(chat)}
    result = _api(token, "getChat", target)
    if result.get("type") != "private" or result.get("id") != int(chat):
        raise ValueError("Private chat mismatch")

    def send(text):
        message = _api(token, "sendMessage", target | {"text": text, "protect_content": True})
        if message.get("chat", {}).get("id") == int(chat) and message.get("message_id"):
            return str(message["message_id"])
        return None

    return "telegram", hashlib.sha256(chat.encode()).hexdigest(), send


def windows(text):
    script = """
    $ErrorActionPreference='Stop'
    Add-Type -AssemblyName System.Windows.Forms
    $icon=New-Object System.Windows.Forms.NotifyIcon
    try {
        $icon.Icon=[System.Drawing.SystemIcons]::Information
        $icon.Visible=$true
        $icon.ShowBalloonTip(6000,'TechJobCrackerAgent',$env:WORKBENCH_NOTICE,'Info')
        Start-Sleep -Seconds 7
    } finally {$icon.Dispose()}
    """
    if os.name != "nt":
        raise OSError("Windows required")
    exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        result = subprocess.run(
            [str(exe), "-NoProfile", "-NonInteractive", "-Command", script],
            env={"SystemRoot": os.environ["SystemRoot"], "WORKBENCH_NOTICE": text},
            creationflags=subprocess.CREATE_NO_WINDOW,
            capture_output=True,
            timeout=15,
        )
        return "windows-api" if result.returncode == 0 else None
    except subprocess.TimeoutExpired:
        return None


def health(report, now, policy):
    local = now.astimezone(PACIFIC)
    start = local.replace(hour=8, minute=0, second=0, microsecond=0)
    end = start.replace(hour=20)
    if local < start or local >= end:
        return "outside"
    last = report["tick"]
    cutoff = max(start, local - timedelta(minutes=policy["stale_minutes"]))
    if local - start >= timedelta(minutes=policy["stale_minutes"]):
        if not last or datetime.fromisoformat(last["slot"]) < cutoff:
            return "gap"
    bad = sum(v["attempt"] in {"failed", "paused", "incomplete"} for v in report["sources"].values())
    if bad >= policy["affected_sources"] or (last and last["state"] == "failed"):
        return "degraded"
    if not last or datetime.fromisoformat(last["slot"]) < start or last["state"] == "running":
        return "waiting"
    return "ok"


def incident(db, condition, at):
    previous = db.execute("SELECT condition FROM incidents ORDER BY id DESC LIMIT 1").fetchone()
    active = previous and previous[0] != "recovered"
    change = None
    if not active and condition in ("gap", "degraded"):
        change = condition
    if active and condition == "ok":
        change = "recovered"
    if change:
        db.execute("INSERT INTO incidents(condition,at) VALUES(?,?)", (change, at))
    return change


def _watermark(state):
    with closing(private(state, False)) as db:
        return db.execute("SELECT coalesce(max(rowid),0) FROM outbox").fetchone()[0]


@contextmanager
def dispatcher(state, target):
    """Only the explicit foreground sender can own a live channel."""
    with collection_lock(state / "dispatch") as held:
        if not held:
            raise RuntimeError("Another dispatcher is active")
        yield (*target, _watermark(state))


def observe(source, state, now):
    # The browser borrows the collector only while a sender is absent.
    with collection_lock(state / "observer") as reader:
        if reader:
            with collection_lock(state / "dispatch") as free:
                if free:
                    return cycle(source, state, now)
    return None


def _queue(db, now, target, change):
    channel, recipient = target[:2] if target else ("silent", "local")
    at = now.astimezone(UTC).isoformat()
    if change:
        key = "health-" + str(db.execute("SELECT max(id) FROM incidents").fetchone()[0])
        db.execute("UPDATE routes SET expired=1 WHERE body IS NOT NULL")
        db.execute(
            "INSERT INTO routes(batch,channel,recipient,due,body) VALUES(?,?,?,?,?)",
            (key, channel, recipient, at, change),
        )


def _payload(db, source, batch, body, floor):
    if body:
        return "Discovery: " + body, []
    actions = statuses(db)
    members = []
    ids = set()
    reviews = set()
    with closing(connect(source, True)) as src:
        src.execute("BEGIN")
        for r in db.execute(
            """SELECT q.rowid event_id,q.*,c.run seen_run,c.scope FROM outbox q JOIN cards c USING(post,version)
            WHERE q.status='proposed' AND batch=? AND (q.rowid>? OR q.rowid IN (SELECT event_id FROM resumable))""",
            (batch, floor),
        ):
            current = actions[r["post"]]
            if current["action"] != "pending" or current["stamp"] != r["stamp"]:
                continue
            try:
                validate_source(src, r["post"], r["version"], r["scope"], r["seen_run"])
            except ValueError:
                continue
            short = hashlib.sha256(r["post"].encode()).hexdigest()[:10]
            members.append(r)
            ids.add(short)
            if r["reason"] == "review":
                reviews.add(short)
    if ids:
        return f"Job inbox: {len(ids)} candidates, {len(reviews)} need review. " + ", ".join(sorted(ids)[:3]), members
    return None, []


def cycle(source, state, now, target=None):
    if target and len(target) == 3:
        with dispatcher(state, target) as live:
            return cycle(source, state, now, live)
    policy = yaml.safe_load(POLICY.read_text(encoding="utf8"))
    report = sync(source, state, now=now, destination=target[:2] if target else None)
    condition = health(report, now, policy)
    at = now.astimezone(UTC).isoformat()
    with closing(private(state, False)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        change = incident(db, condition, at)
        _queue(db, now, target, change)
        db.execute(
            "INSERT OR IGNORE INTO pulses VALUES(?,?,?,?)",
            (at, condition, report["added"], report["notifications"]["proposed"]),
        )
        result = dict(health=condition, incident=change, sent=0, proposals=report["notifications"]["proposed"])
        if not target or grouping(0, False, now)[0].startswith("morning"):
            return result
        channel, recipient, send, floor = target
        last = db.execute(
            "SELECT max(reserved) FROM routes WHERE channel=? AND recipient=?", (channel, recipient)
        ).fetchone()[0]
        if last and (now - datetime.fromisoformat(last)).total_seconds() < policy["minimum_interval_seconds"]:
            return result
        db.execute(
            """CREATE TEMP TABLE resumable AS SELECT event_id FROM recovery_members
                      WHERE channel=? AND recipient=?""",
            (channel, recipient),
        )
        rows = db.execute(
            """SELECT batch,body,due FROM routes WHERE channel=? AND recipient=? AND reserved IS NULL
            AND body IS NOT NULL AND expired=0 AND due<=?
            UNION ALL SELECT batch,NULL,max(due) FROM outbox
            WHERE status='proposed' AND (rowid>? OR rowid IN (SELECT event_id FROM resumable))
            GROUP BY batch HAVING max(due)<=?
            ORDER BY 3,1""",
            (channel, recipient, at, floor, at),
        ).fetchall()
        for batch, body, due in rows:
            message, members = _payload(db, source, batch, body, floor)
            if not message:
                continue
            if members:
                from .workbench_evidence import current_evidence

                if not current_evidence(db, state):
                    return result
                # The grouping key can receive more events after this message is sealed.
                batch = "message-" + str(min(r["event_id"] for r in members))
                db.execute(
                    "INSERT INTO routes(batch,channel,recipient,due) VALUES(?,?,?,?)", (batch, channel, recipient, due)
                )
                db.executemany(
                    "INSERT INTO message_members VALUES(?,?,?,?,?,?,?)",
                    ((channel, recipient, batch, r["run"], r["post"], r["kind"], r["version"]) for r in members),
                )
                db.executemany("UPDATE outbox SET status='sealed' WHERE rowid=?", ((r["event_id"],) for r in members))
            db.execute("UPDATE routes SET reserved=? WHERE batch=?", (at, batch))
            status = attempt(state, channel, recipient, batch, lambda text=message: send(text), connection=db)
            result.update(outcome=status, sent=int(status == "accepted"))
            break
        return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--deliver", choices=["windows", "telegram"])
    parser.add_argument("--confirm-chat")
    args = parser.parse_args()
    target = None
    if args.deliver == "windows":
        target = ("windows", "local", windows)
    if args.deliver == "telegram":
        target = telegram(args.confirm_chat)
    with dispatcher(args.state, target) if target else nullcontext() as live:
        run(args, live)


def run(args, target):
    delay = yaml.safe_load(POLICY.read_text(encoding="utf8"))["poll_seconds"]
    while True:
        try:
            now = datetime.now(UTC)
            result = cycle(args.source, args.state, now, target) if target else observe(args.source, args.state, now)
            print(json.dumps(result if result is not None else {"status": "dispatcher_active"}), flush=True)
        except (OSError, sqlite3.Error, ValueError, yaml.YAMLError):
            print("Sync failed. Check local input and state.", flush=True)
            if not args.watch:
                raise SystemExit(1) from None
        if not args.watch:
            break
        time.sleep(max(10, delay))


if __name__ == "__main__":
    main()
