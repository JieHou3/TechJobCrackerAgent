"""Private read model for completed Phase 1 observations."""

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from .workbench_evidence import refresh

DDL = """
CREATE TABLE IF NOT EXISTS rehearsals(
    id TEXT PRIMARY KEY, draft TEXT NOT NULL, template TEXT NOT NULL, status TEXT NOT NULL,
    started TEXT NOT NULL, finished TEXT, report TEXT);
CREATE TABLE IF NOT EXISTS question_decisions(
    snapshot TEXT,question TEXT,revision INTEGER,disposition TEXT NOT NULL,at TEXT NOT NULL,
    PRIMARY KEY(snapshot,question,revision));
CREATE TABLE IF NOT EXISTS draft_registry(
    name TEXT PRIMARY KEY,post TEXT,version TEXT,seq INTEGER,digest TEXT,checksum TEXT);
CREATE TABLE IF NOT EXISTS question_flags(
    snapshot TEXT,question TEXT,revision INTEGER,flag INTEGER,at TEXT,
    PRIMARY KEY(snapshot,question,revision));
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT);
CREATE TABLE IF NOT EXISTS progress(scope TEXT PRIMARY KEY,run INTEGER);
CREATE TABLE IF NOT EXISTS events(run INTEGER,scope TEXT,post TEXT,kind TEXT,version TEXT,
  recovery INTEGER,baseline INTEGER,observed TEXT,PRIMARY KEY(run,scope,post,kind));
CREATE TABLE IF NOT EXISTS cards(post TEXT PRIMARY KEY,job TEXT,scope TEXT,version TEXT,
  url TEXT,first_seen TEXT,seen TEXT,data TEXT,run INTEGER);
CREATE INDEX IF NOT EXISTS events_by_post ON events(post,kind,run);
CREATE TABLE IF NOT EXISTS reviews(seq INTEGER PRIMARY KEY,post TEXT,version TEXT,stamp TEXT,at TEXT,
  previous TEXT,action TEXT,priority TEXT,note TEXT,refs TEXT);
CREATE TABLE IF NOT EXISTS packets(seq INTEGER PRIMARY KEY,body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS review_metrics(seq INTEGER PRIMARY KEY,seconds INTEGER,audit TEXT);
CREATE TABLE IF NOT EXISTS outbox(run INTEGER,post TEXT,kind TEXT,version TEXT,stamp TEXT,reason TEXT,
    status TEXT,batch TEXT,due TEXT,created TEXT,PRIMARY KEY(run,post,kind));
CREATE TABLE IF NOT EXISTS recovery_members(event_id INTEGER PRIMARY KEY,slot TEXT,channel TEXT,recipient TEXT);
CREATE TABLE IF NOT EXISTS message_members(channel TEXT,recipient TEXT,batch TEXT,run INTEGER,post TEXT,
    kind TEXT,version TEXT,PRIMARY KEY(run,post,kind));
CREATE TABLE IF NOT EXISTS attempts(channel TEXT,recipient TEXT,batch TEXT,status TEXT,started TEXT,finished TEXT,
    receipt TEXT,PRIMARY KEY(channel,recipient,batch));
CREATE TABLE IF NOT EXISTS incidents(id INTEGER PRIMARY KEY,condition TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS pulses(at TEXT PRIMARY KEY,condition TEXT,added INTEGER,proposed INTEGER);
CREATE TABLE IF NOT EXISTS routes(batch TEXT PRIMARY KEY,channel TEXT,recipient TEXT,due TEXT,
    body TEXT,reserved TEXT,expired INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS paths(post TEXT,scope TEXT,url TEXT,PRIMARY KEY(post,scope));
CREATE TABLE IF NOT EXISTS topics(source TEXT PRIMARY KEY,snapshot INTEGER,at TEXT);
CREATE TABLE IF NOT EXISTS leads(source TEXT,url TEXT,data TEXT,PRIMARY KEY(source,url));
"""


def connect(path, readonly=False):
    db = sqlite3.connect(path.resolve().as_uri() + ("?mode=ro" if readonly else "?mode=rwc"), uri=True)
    db.row_factory = sqlite3.Row
    return db


def private(state, readonly=True):
    path = state / "workbench.sqlite"
    if path.is_symlink():
        raise ValueError("Unexpected private database link")
    if not readonly:
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = connect(path, readonly)
    if not readonly:
        try:
            if db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
                db.execute("SELECT key FROM meta LIMIT 0")
            db.executescript(DDL)
        except Exception:
            db.close()
            raise
    return db


def _has(src, table):
    return src.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()


def _topics(src, out):
    if _has(src, "discovery_curated_snapshots"):
        for source, snapshot, at in src.execute("""SELECT source,max(snapshot_id),observed_at
            FROM discovery_curated_snapshots GROUP BY source"""):
            old = out.execute("SELECT snapshot FROM topics WHERE source=?", (source,)).fetchone()
            if old and old[0] == snapshot:
                continue
            if old and old[0] > snapshot:
                raise ValueError("Topic history rewound")
            out.execute("DELETE FROM leads WHERE source=?", (source,))
            out.executemany(
                "INSERT INTO leads VALUES(?,?,?)",
                (
                    (source, url, data)
                    for url, data in src.execute(
                        "SELECT url,data FROM discovery_curated_observations WHERE snapshot_id=?", (snapshot,)
                    )
                ),
            )
            out.execute("INSERT OR REPLACE INTO topics VALUES(?,?,?)", (source, snapshot, at))
    return out.execute("SELECT count(*) FROM leads").fetchone()[0]


def _refresh(src, out):
    # Use the same per-post ranking as the discovery eligibility reader.
    out.execute("DELETE FROM paths")
    active = set()
    old = {r[0]: tuple(r[1:]) for r in out.execute("SELECT post,scope,version,job FROM cards")}
    for row in src.execute("""SELECT post_id,scope,version_hash,job_id,url,first_seen_at,last_seen_at,
            last_seen_run,state,detail_pending FROM job_observations
            ORDER BY post_id,last_seen_run DESC,detail_pending,scope"""):
        post, scope, version, job, url, first, seen, run, status, pending = row
        if status == "active":
            out.execute("INSERT INTO paths VALUES(?,?,?)", (post, scope, url))
        if post in active:
            continue
        active.add(post)
        if status != "active" or pending or not version:
            continue
        if old.get(post) == (scope, version, job):
            out.execute("UPDATE cards SET seen=?,run=?,url=? WHERE post=?", (seen, run, url, post))
        else:
            body = src.execute(
                "SELECT data FROM job_versions WHERE scope=? AND post_id=? AND version_hash=?", (scope, post, version)
            ).fetchone()
            if not body or json.loads(body[0]).get("id") != post:
                continue
            out.execute(
                "INSERT OR REPLACE INTO cards VALUES(?,?,?,?,?,?,?,?,?)",
                (post, job, scope, version, url, first, seen, body[0], run),
            )
        old.pop(post, None)
    out.executemany("DELETE FROM cards WHERE post=?", ((p,) for p in old))


def _sources(src):
    return {
        s: dict(run=r or 0, complete_at=t, attempt=status, attempt_run=n)
        for s, r, t, status, n in src.execute("""WITH latest AS (
                SELECT scope,status,max(run_id) n FROM discovery_source_runs GROUP BY scope)
                SELECT l.scope,s.last_complete_run,s.last_complete_at,l.status,l.n
                FROM latest l LEFT JOIN discovery_sources s USING(scope)""")
    }


def sync(source: Path, state: Path, *, now=None, destination=None):
    from .workbench_outbox import stage

    target = state / "workbench.sqlite"
    if source.exists() and target.exists() and source.samefile(target):
        raise ValueError("Separate state required")
    with closing(connect(source, True)) as src:
        src.execute("BEGIN")
        if src.execute("SELECT version FROM discovery_schema").fetchone()[0] != 1:
            raise ValueError("Unsupported discovery schema")
        with closing(private(state, False)) as out, out:
            out.execute("BEGIN IMMEDIATE")
            meta = dict(out.execute("SELECT * FROM meta"))
            origin = str(source.resolve())
            if meta.get("origin", origin) != origin:
                raise ValueError("State belongs to another source")
            baseline = "origin" not in meta
            sources = _sources(src)
            progress = dict(out.execute("SELECT * FROM progress"))
            if any(s not in sources or sources[s]["run"] < v for s, v in progress.items()):
                raise ValueError("Source history rewound")
            tick = None
            recovery = {}
            if _has(src, "discovery_ticks"):
                last = src.execute("""SELECT slot,state,finished_at,missed_slots FROM discovery_ticks
                    ORDER BY slot DESC LIMIT 1""").fetchone()
                tick = dict(last) if last else None
                for slot, raw in src.execute(
                    "SELECT slot,report FROM discovery_ticks WHERE missed_slots>0 "
                    "AND state!='running' AND report IS NOT NULL"
                ):
                    recovery[json.loads(raw).get("run_id")] = slot
                if _has(src, "discovery_tick_interruptions"):
                    for slot, raw in src.execute("SELECT slot,report FROM discovery_tick_interruptions"):
                        prior = json.loads(raw or "{}")
                        if prior.get("missed_slots", 0) > 0:
                            recovery[prior.get("run_id")] = slot
            waiting = set()
            if tick and tick["state"] == "running" and tick["missed_slots"] > 0:
                # The scheduler serializes collection. Older runs may still be unconsumed.
                if "started_at" in {r[1] for r in src.execute("PRAGMA table_info(discovery_ticks)")}:
                    waiting = {
                        r[0]
                        for r in src.execute(
                            """SELECT id FROM discovery_runs
                         WHERE started_at >= (SELECT started_at FROM discovery_ticks WHERE slot=?)""",
                            (tick["slot"],),
                        )
                    }
                else:
                    waiting = {max((s["run"] for s in sources.values()), default=0)}
            changed = baseline
            added = 0
            for scope, info in sources.items():
                previous = progress.get(scope, 0)
                end = info["run"]
                if end == previous:
                    continue
                changed = True
                for run, post, kind, data in src.execute(
                    """SELECT e.run_id,e.post_id,e.kind,e.data
                    FROM discovery_events e JOIN discovery_source_runs r USING(scope,run_id)
                    WHERE r.status='complete' AND e.scope=? AND e.run_id>? AND e.run_id<=?
                    ORDER BY e.run_id""",
                    (scope, previous, end),
                ):
                    event = json.loads(data)
                    quiet = baseline or kind == "baseline"
                    out.execute(
                        "INSERT INTO events VALUES(?,?,?,?,?,?,?,?)",
                        (
                            run,
                            scope,
                            post,
                            kind,
                            event.get("version_hash"),
                            run in recovery or run in waiting,
                            quiet,
                            event.get("last_seen_at"),
                        ),
                    )
                    added += int(not quiet)
                out.execute("INSERT OR REPLACE INTO progress VALUES(?,?)", (scope, end))
            if changed:
                _refresh(src, out)
            topics = _topics(src, out)
            assessed = refresh(out, state)
            keys = set(map(tuple, out.execute("SELECT job,post,version FROM cards")))
            isolated = sum(
                tuple(r) not in keys
                for r in src.execute(
                    "SELECT job_id,post_id,version_hash FROM analysis_queue WHERE status='analysis_pending'"
                )
            )
            from .workbench_outbox import grouping

            now = now or datetime.now(UTC)
            for run, slot in out.execute("""SELECT DISTINCT q.run,m.slot FROM outbox q
                JOIN recovery_members m ON m.event_id=q.rowid WHERE q.status='held'""").fetchall():
                if recovery.get(run) == slot:
                    batch, due = grouping(run, True, now)
                    out.execute(
                        "UPDATE outbox SET status='proposed',batch=?,due=? WHERE run=? AND status='held'",
                        (batch, due, run),
                    )
            notifications = stage(out, now)
            for run in waiting:
                out.execute(
                    """INSERT OR IGNORE INTO recovery_members
                    SELECT rowid,?,?,? FROM outbox WHERE run=? AND status='proposed'""",
                    (tick["slot"], *(destination or (None, None)), run),
                )
                held = out.execute("UPDATE outbox SET status='held' WHERE run=? AND status='proposed'", (run,)).rowcount
                notifications["proposed"] -= held
                notifications["held"] = notifications.get("held", 0) + held
            report = dict(
                baseline=baseline,
                added=added,
                assessed=assessed,
                notifications=notifications,
                active=len(keys),
                isolated=isolated,
                leads=topics,
                sources=sources,
                tick=tick,
                read_at=datetime.now(UTC).isoformat(),
                topics=[dict(r) for r in out.execute("SELECT * FROM topics")],
            )
            out.executemany(
                "INSERT OR REPLACE INTO meta VALUES(?,?)", [("origin", origin), ("health", json.dumps(report))]
            )
            return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["sync"])
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--state", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(sync(args.source, args.state)))


if __name__ == "__main__":
    main()
