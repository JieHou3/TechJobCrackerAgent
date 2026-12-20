"""Local notification decisions, offline replay and durable transport receipts."""

import argparse
import json
from collections import Counter
from contextlib import closing, nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .workbench import private
from .workbench_review import statuses


def grouping(run, recovery, now):
    local = now.astimezone(ZoneInfo("America/Los_Angeles"))
    if not 8 <= local.hour < 20:
        opening = (local + timedelta(days=int(local.hour >= 20))).replace(hour=8, minute=0, second=0, microsecond=0)
        return "morning-" + str(opening.date()), opening.astimezone(UTC).isoformat()
    return ("recovery-" if recovery else "run-") + str(run), now.astimezone(UTC).isoformat()


def decisions(db, run=None):
    where = "e.baseline=0 AND q.post IS NULL" if run is None else "e.run=? AND e.kind='new'"
    rows = db.execute(
        """SELECT e.run,e.post,e.kind,e.version,e.recovery,e.observed,v.priority
        FROM events e LEFT JOIN cards c ON c.post=e.post AND c.version=e.version
        LEFT JOIN evidence v ON v.post=c.post AND v.version=c.version
        LEFT JOIN outbox q ON q.run=e.run AND q.post=e.post AND q.kind=e.kind
        WHERE """
        + where
        + " ORDER BY e.run",
        () if run is None else (run,),
    )
    for row in rows:
        reason = row["priority"] or "stale"
        if db.execute(
            """SELECT 1 FROM events WHERE post=? AND run>? AND kind IN
                ('changed','reopened','closed','missing')""",
            (row["post"], row["run"]),
        ).fetchone():
            reason = "stale"
        if row["kind"] not in ("new", "changed", "reopened"):
            reason = "not_new"
        yield row, reason


def stage(db, now):
    pending = list(decisions(db))
    actions = statuses(db) if pending or db.execute("SELECT 1 FROM outbox WHERE status='proposed'").fetchone() else {}
    for row, reason in pending:
        run, post, kind, version, recovery = row[:5]
        review = actions.get(post, {})
        if review.get("action", "pending") != "pending":
            reason = "reviewed"
        status = "proposed" if reason in ("review", "priority") else "suppressed"
        batch, due = grouping(run, recovery, now)
        db.execute(
            "INSERT OR IGNORE INTO outbox VALUES(?,?,?,?,?,?,?,?,?,?)",
            (run, post, kind, version, review.get("stamp"), reason, status, batch, due, now.isoformat()),
        )
    for run, post, stamp in db.execute("SELECT run,post,stamp FROM outbox WHERE status='proposed'").fetchall():
        review = actions.get(post, {})
        if review.get("stamp") != stamp or review.get("action") != "pending":
            db.execute("UPDATE outbox SET status='cancelled' WHERE run=? AND post=?", (run, post))
    counts = dict.fromkeys(["proposed", "suppressed", "cancelled"], 0)
    counts.update(db.execute("SELECT status,count(*) FROM outbox GROUP BY status"))
    counts["baseline"] = db.execute("SELECT count(*) FROM events WHERE baseline=1").fetchone()[0]
    counts["reasons"] = dict(db.execute("SELECT reason,count(*) FROM outbox GROUP BY reason"))
    return counts


def preview(state):
    with closing(private(state)) as db:
        return [
            dict(row)
            for row in db.execute("""SELECT batch,max(due) due,count(distinct post) count,
            count(distinct CASE WHEN reason='review' THEN post END) needs_review
            FROM outbox WHERE status='proposed' GROUP BY batch ORDER BY due""")
        ]


def replay(state, run):
    with closing(private(state)) as db:
        db.execute("BEGIN")
        reasons = Counter()
        posts = set()
        batches = set()
        for row, reason in decisions(db, run):
            reasons[reason] += 1
            if reason in ("priority", "review"):
                posts.add(row["post"])
                observed = datetime.fromisoformat(row["observed"]) if row["observed"] else datetime.now(UTC)
                batches.add(grouping(run, row["recovery"], observed)[0])
        return dict(
            run=run,
            observed=sum(reasons.values()),
            current_reasons=reasons,
            candidates=len(posts),
            digests=len(batches),
            batches=sorted(batches),
            sent=0,
        )


def attempt(state, channel, recipient, batch, send, *, connection=None):
    key = (channel, recipient, batch)
    context = nullcontext(connection) if connection is not None else closing(private(state, False))
    with context as db, db:
        started = datetime.now(UTC).isoformat()
        claimed = db.execute("INSERT OR IGNORE INTO attempts VALUES(?,?,?,'unknown',?,NULL,NULL)", (*key, started))
        db.commit()
        if not claimed.rowcount:
            return db.execute(
                "SELECT status FROM attempts WHERE channel=? AND recipient=? AND batch=?", key
            ).fetchone()[0]
        receipt = None
        try:
            receipt = send()
            status = "accepted" if receipt else "unknown"
        except ConnectionRefusedError:
            status = "offline"
        except OSError:
            status = "unknown"
        db.execute(
            """UPDATE attempts SET status=?,finished=?,receipt=?
            WHERE channel=? AND recipient=? AND batch=?""",
            (status, datetime.now(UTC).isoformat(), receipt, *key),
        )
        return status


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--replay", type=int)
    args = parser.parse_args()
    print(json.dumps(preview(args.state) if args.replay is None else replay(args.state, args.replay)))


if __name__ == "__main__":
    main()
