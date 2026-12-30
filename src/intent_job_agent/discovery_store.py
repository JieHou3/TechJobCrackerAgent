"""Phase 1 ledger. Source snapshots, posting versions and events commit together."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import islice
from pathlib import Path
from tempfile import mkstemp
from typing import TYPE_CHECKING, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .boards import BoardSpec
from .domain import InvariantError, Job
from .duplicates import link_key
from .workday_board import canonical_posting_path

if TYPE_CHECKING:
    from .store import Store

SCHEMA_VERSION = 1
ANALYZER_VERSION = "pending-v1"
TIME_FIELDS = {"updated_at", "published_at", "created_at", "posted_at", "source_posted_label"}
TRACKING = {"gh_src", "lever-source", "gclid", "fbclid", "msclkid"}

SCHEMA = (
    "CREATE TABLE discovery_schema (version INTEGER NOT NULL)",
    """CREATE TABLE discovery_sources (
        scope TEXT PRIMARY KEY, provider TEXT NOT NULL, board TEXT NOT NULL, company TEXT NOT NULL,
        last_complete_run INTEGER, last_complete_at TEXT
    )""",
    """CREATE TABLE discovery_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT NOT NULL, finished_at TEXT
    )""",
    """CREATE TABLE discovery_source_runs (
        run_id INTEGER NOT NULL, scope TEXT NOT NULL, ordinal INTEGER NOT NULL, status TEXT NOT NULL,
        report TEXT, PRIMARY KEY (run_id, scope)
    )""",
    """CREATE TABLE job_observations (
        scope TEXT NOT NULL, post_id TEXT NOT NULL, job_id TEXT NOT NULL, first_seen_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL, last_seen_run INTEGER NOT NULL, url TEXT NOT NULL,
        updated_at TEXT, last_published_at TEXT, requisition TEXT, detail_pending INTEGER NOT NULL,
        version_hash TEXT, missing_since TEXT, state TEXT NOT NULL, detail_checked_run INTEGER,
        PRIMARY KEY (scope, post_id)
    )""",
    "CREATE INDEX discovery_postings_by_job ON job_observations (job_id, post_id, last_seen_run)",
    "CREATE INDEX discovery_postings_by_source_id ON job_observations (post_id, last_seen_run)",
    """CREATE TABLE discovery_job_links (
        job_id TEXT NOT NULL, scope TEXT NOT NULL, post_id TEXT NOT NULL, url TEXT NOT NULL,
        PRIMARY KEY (scope, post_id, url)
    )""",
    """CREATE TABLE job_versions (
        scope TEXT NOT NULL, post_id TEXT NOT NULL, version_hash TEXT NOT NULL,
        observed_at TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (scope, post_id, version_hash)
    )""",
    """CREATE TABLE discovery_events (
        run_id INTEGER NOT NULL, scope TEXT NOT NULL, post_id TEXT NOT NULL, kind TEXT NOT NULL,
        data TEXT NOT NULL, PRIMARY KEY (run_id, scope, post_id, kind)
    )""",
    """CREATE TABLE analysis_queue (
        job_id TEXT NOT NULL, version_hash TEXT NOT NULL, analyzer_version TEXT NOT NULL, scope TEXT NOT NULL,
        post_id TEXT NOT NULL, status TEXT NOT NULL, PRIMARY KEY (job_id, version_hash, analyzer_version)
    )""",
)


@dataclass(frozen=True)
class FetchResult:
    jobs: list[Job] = field(default_factory=list)
    status: Literal["complete", "incomplete", "failed", "paused", "deferred"] = "complete"
    error: str | None = None
    retry_at: str | None = None
    detail_errors: dict[str, str] = field(default_factory=dict)
    detail_deferred: set[str] = field(default_factory=set)
    pages: int | None = None
    received: int | None = None


def stamp(now: datetime) -> str:
    return now.astimezone(UTC).isoformat(timespec="microseconds")


def installed(db: sqlite3.Connection) -> bool:
    return (
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='discovery_schema'").fetchone() is not None
    )


def _backup(path: Path) -> None:
    fd, name = mkstemp(prefix=".discovery-backup-", dir=path.parent)
    os.close(fd)
    try:
        with (
            closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as src,
            closing(sqlite3.connect(name)) as dst,
        ):
            src.backup(dst)
        os.replace(name, path.with_name(f"{path.name}.pre-discovery-v{SCHEMA_VERSION}.bak"))
    finally:
        with suppress(FileNotFoundError):
            Path(name).unlink()


def _check_version(db: sqlite3.Connection) -> None:
    versions = [row[0] for row in db.execute("SELECT version FROM discovery_schema")]
    if versions != [SCHEMA_VERSION]:
        raise InvariantError("Unsupported discovery database schema")


def migrate(store: Store) -> None:
    if installed(store.db):
        _check_version(store.db)
        return
    with store.exclusive():
        if installed(store.db):
            _check_version(store.db)
            return
        # A reservation excludes other writers but lets the separate backup connection take a consistent read.
        _backup(store.path)
        for statement in SCHEMA:
            store.db.execute(statement)
        store.db.execute("INSERT INTO discovery_schema VALUES (?)", (SCHEMA_VERSION,))


def _digest(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def scope_key(spec: BoardSpec) -> str:
    return _digest(
        [
            spec.provider,
            spec.board,
            sorted({word.casefold() for word in spec.title_include}),
            sorted({country.strip().casefold() for country in spec.country_include}),
        ]
    )


def begin_run(store: Store, sources: list[BoardSpec], now: datetime, *, scheduled_slot: str | None = None) -> int:
    with store.exclusive():
        run_id = store.db.execute("INSERT INTO discovery_runs (started_at) VALUES (?)", (stamp(now),)).lastrowid
        if scheduled_slot is not None:
            linked = store.db.execute(
                """UPDATE discovery_ticks SET report=json_set(report,'$.run_id',?)
                WHERE slot=? AND state='running' AND json_extract(report,'$.status')='running'
                AND json_extract(report,'$.run_id') IS NULL""",
                (run_id, scheduled_slot),
            )
            if linked.rowcount != 1:
                raise InvariantError("Expected one unlinked active discovery tick")
        for index, spec in enumerate(sources):
            key = scope_key(spec)
            store.db.execute(
                "INSERT INTO discovery_sources (scope,provider,board,company) VALUES (?,?,?,?) "
                "ON CONFLICT(scope) DO UPDATE SET company=excluded.company",
                (key, spec.provider, spec.board, spec.company),
            )
            store.db.execute(
                "INSERT INTO discovery_source_runs (run_id,scope,ordinal,status) VALUES (?,?,?,'running')",
                (run_id, key, index),
            )
    return run_id


def _canonical_url(link: str) -> str:
    try:
        url = urlsplit(link.strip())
    except ValueError:
        return ""
    if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None:
        return ""
    query = [
        (key, value)
        for key, value in parse_qsl(url.query, keep_blank_values=True)
        if key.casefold() not in TRACKING and not key.casefold().startswith("utm_")
    ]
    return urlunsplit(
        (url.scheme.lower(), url.netloc.lower(), canonical_posting_path(url) or "/", urlencode(query), url.fragment)
    )


def _text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def _version(job: Job) -> str:
    attrs = {
        key: (_canonical_url(value) if key == "apply_url" else _text(value))
        for key, value in job.attributes.items()
        if key not in TIME_FIELDS and key not in {"greenhouse_post_id", "requisition_id", "avature_job_id"}
    }
    return _digest(
        [
            _text(job.title),
            _text(job.location),
            _text(job.description),
            _canonical_url(job.url),
            attrs,
            job.salary.model_dump(mode="json") if job.salary else None,
        ]
    )


class Identity:
    """Strong keys keep legacy IDs intact. An ambiguous match stays distinct and needs review."""

    def __init__(self, store: Store):
        self.urls: dict[str, dict[str, None]] = defaultdict(dict)
        self.reqs: dict[tuple[str, str], dict[str, None]] = defaultdict(dict)
        self.titles: dict[tuple[str, str], dict[str, None]] = defaultdict(dict)
        self.temporary_titles: list[tuple[tuple[str, str], str]] = []
        self.rebuild_after_source = False
        # A URL can attach a legacy row once. Never let it collapse two official postings.
        bound = set()
        self.conflicts = set()
        for job_id, count in store.db.execute(
            "SELECT job_id, count(DISTINCT post_id) FROM job_observations GROUP BY job_id"
        ):
            bound.add(job_id)
            if count > 1:
                self.conflicts.add(job_id)
        self.jobs = {job.id: job for job in store.jobs()}
        for job in self.jobs.values():
            self.add(job, job.id)
        for row in store.db.execute("SELECT job_id,url FROM discovery_job_links"):
            self.urls[row["url"]][row["job_id"]] = None
        for row in store.db.execute("""
            SELECT o.job_id, o.requisition, s.company, s.board
            FROM job_observations o JOIN discovery_sources s USING (scope) WHERE o.requisition IS NOT NULL
        """):
            self.reqs[_text(row["company"] or row["board"]).casefold(), row["requisition"]][row["job_id"]] = None
        self.unbound = self.jobs.keys() - bound
        self.shared_links: set[str] = set()
        self.applied = {job_id for job_id, row in store.applications().items() if row["status"] == "applied"}

    @staticmethod
    def links(job: Job) -> set[str]:
        urls = (job.url, job.attributes.get("apply_url", ""))
        # Use the existing posting-link recognizer to screen out careers home pages. Keep our
        # conservative URL key for comparison so meaningful queries and path casing survive.
        return {key for url in urls if (key := _canonical_url(url)) and link_key(key) is not None}

    def add(self, job: Job, job_id: str) -> None:
        for url in self.links(job):
            self.urls[url][job_id] = None
        if (req := job.attributes.get("requisition_id")) and job.company:
            self.reqs[_text(job.company).casefold(), req][job_id] = None
        if job.company:
            key = (_text(job.company).casefold(), _text(job.title).casefold())
            canonical = self.jobs[job_id]
            canonical_key = (_text(canonical.company).casefold(), _text(canonical.title).casefold())
            if key != canonical_key and job_id not in self.titles[key]:
                self.temporary_titles.append((key, job_id))
            self.titles[key][job_id] = None

    def resolve(self, job: Job) -> tuple[str, list[str]]:
        if job.id in self.jobs:
            return job.id, []
        # Limit each lookup before combining buckets: a placeholder can occur thousands of times.
        links = self.links(job)
        by_url = {known for link in links for known in islice(self.urls.get(link, ()), 5)}
        company = _text(job.company).casefold()
        req = job.attributes.get("requisition_id")
        if len(by_url) == 1 and self.shared_links.isdisjoint(links):
            known = next(iter(by_url))
            old = self.jobs[known]
            if (
                known in self.unbound
                and not old.attributes.get("greenhouse_post_id")
                and not old.attributes.get("avature_job_id")
                and (not old.company or not company or _text(old.company).casefold() == company)
                and (not req or old.attributes.get("requisition_id") in {None, req})
            ):
                return known, []
        hints = by_url
        if req:
            hints.update(islice(self.reqs.get((company, req), ()), 5))
        if not hints:
            for known in islice(self.titles.get((company, _text(job.title).casefold()), ()), 5):
                if not req or self.jobs[known].attributes.get("requisition_id") in {None, req}:
                    hints.add(known)
        return job.id, sorted(hints)[:5]


class IdentityCache:
    """Reuse one sweep's matching state while preserving transaction visibility."""

    def __init__(self, store: Store):
        self.store = store
        self.identity: Identity | None = None
        self.generation: tuple[int, int] | None = None

    def _generation(self) -> tuple[int, int]:
        db = self.store.db
        return db.execute("PRAGMA data_version").fetchone()[0], db.total_changes

    def current(self) -> Identity:
        if self.identity is None or self.generation != self._generation():
            self.identity = Identity(self.store)
        return self.identity

    def completed_source(self) -> None:
        if self.identity is None:
            return
        if self.identity.rebuild_after_source:
            self.identity = None
            return
        for key, job_id in self.identity.temporary_titles:
            self.identity.titles[key].pop(job_id, None)
        self.identity.temporary_titles.clear()
        self.generation = self._generation()


def observed_open(db: sqlite3.Connection, job_id: str) -> bool | None:
    if not installed(db):
        return None
    # A changed filter may create another scope for the same posting. Only its most recent sighting owns lifecycle.
    row = db.execute(
        """
        SELECT max(o.state != 'closed') AS active FROM job_observations o
        WHERE o.job_id = ? AND o.last_seen_run = (
            SELECT max(p.last_seen_run) FROM job_observations p WHERE p.job_id=o.job_id AND p.post_id=o.post_id
        )
    """,
        (job_id,),
    ).fetchone()
    return None if row[0] is None else bool(row[0])


def record_event(db: sqlite3.Connection, run_id: int, scope: str, row: sqlite3.Row, kind: str, **extra) -> None:
    job = extra.pop("job", None)
    event = {
        "kind": kind,
        "job_id": row["job_id"],
        "post_id": row["post_id"],
        "url": row["url"],
        "first_seen_at": row["first_seen_at"],
        "last_seen_at": row["last_seen_at"],
        "source_updated_at": row["updated_at"],
        "source_last_published_at": row["last_published_at"],
        "original_published_at": None,
        "version_hash": row["version_hash"],
        **extra,
    }
    if job is not None:
        event.update(title=job.title, company=job.company, location=job.location)
        if label := job.attributes.get("source_posted_label"):
            event["source_posted_label"] = label
    db.execute(
        "INSERT INTO discovery_events VALUES (?,?,?,?,?)",
        (run_id, scope, row["post_id"], kind, json.dumps(event)),
    )


def detail_schedule(db: sqlite3.Connection, spec: BoardSpec) -> dict[str, int]:
    if spec.provider not in {"avature", "workday"}:
        return {}
    return dict(
        db.execute(
            "SELECT post_id,detail_checked_run FROM job_observations WHERE scope=? AND detail_checked_run IS NOT NULL",
            (scope_key(spec),),
        )
    )


def _observe(
    store: Store,
    identity: Identity,
    run_id: int,
    key: str,
    job: Job,
    at: str,
    baseline: bool,
    detail_error: str | None,
    deferred: bool,
    source_company: str,
) -> None:
    db = store.db
    previous = db.execute("SELECT * FROM job_observations WHERE scope=? AND post_id=?", (key, job.id)).fetchone()
    related = db.execute(
        "SELECT * FROM job_observations WHERE post_id=? ORDER BY last_seen_run DESC LIMIT 1", (job.id,)
    ).fetchone()
    if related is not None:
        job_id, possible_duplicates = related["job_id"], []
    else:
        job_id, possible_duplicates = identity.resolve(job)
    identity.unbound.discard(job_id)
    new = job_id not in identity.jobs
    if new:
        identity.jobs[job_id] = job
        store.add_job(job)
    req = job.attributes.get("requisition_id")
    if (previous and previous["requisition"] != req) or (req and _text(source_company) != _text(job.company)):
        identity.rebuild_after_source = True
    identity.add(job, job_id)
    db.executemany(
        "INSERT OR IGNORE INTO discovery_job_links VALUES (?,?,?,?)",
        [(job_id, key, job.id, url) for url in sorted(identity.links(job))],
    )

    prior = previous or related
    old_hash = prior["version_hash"] if prior else None
    pending = bool(prior["detail_pending"] if prior else True) if deferred else not job.description.strip()
    has_detail = not deferred and not pending
    version = _version(job) if has_detail else old_hash
    if has_detail:
        db.execute(
            "INSERT OR IGNORE INTO job_versions VALUES (?,?,?,?,?)", (key, job.id, version, at, job.model_dump_json())
        )
    row = db.execute(
        """
        INSERT INTO job_observations
            (scope,post_id,job_id,first_seen_at,last_seen_at,last_seen_run,url,updated_at,
             last_published_at,requisition,detail_pending,version_hash,missing_since,state,detail_checked_run)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,NULL,'active',?)
        ON CONFLICT(scope,post_id) DO UPDATE SET
            last_seen_at=excluded.last_seen_at,last_seen_run=excluded.last_seen_run,url=excluded.url,
            updated_at=excluded.updated_at,last_published_at=excluded.last_published_at,
            requisition=excluded.requisition,detail_pending=excluded.detail_pending,version_hash=excluded.version_hash,
            missing_since=NULL,state='active',
            detail_checked_run=coalesce(excluded.detail_checked_run,job_observations.detail_checked_run)
        RETURNING *
    """,
        (
            key,
            job.id,
            job_id,
            at,
            at,
            run_id,
            job.url,
            job.attributes.get("updated_at"),
            job.attributes.get("published_at"),
            job.attributes.get("requisition_id"),
            pending,
            version,
            None if deferred else run_id,
        ),
    ).fetchone()
    event = None
    if related is not None and related["state"] == "closed":
        event = "reopened"
    elif previous is None and related is None:
        event = ("baseline" if baseline else "new") if new else "new_source"
    elif has_detail and version != old_hash:
        event = "changed"
    applied = job_id in identity.applied
    needs_analysis = bool(event and has_detail and not applied)
    if needs_analysis:
        db.execute(
            "INSERT OR IGNORE INTO analysis_queue VALUES (?,?,?,?,?,'analysis_pending')",
            (job_id, version, ANALYZER_VERSION, key, job.id),
        )
    if event:
        record_event(
            db,
            run_id,
            key,
            row,
            event,
            job=job,
            analysis_pending=needs_analysis,
            detail_pending=pending,
            detail_error=detail_error,
            already_applied=applied,
            possible_duplicates=possible_duplicates,
            stale_analysis=event in {"changed", "reopened"} and bool(identity.jobs[job_id].tags),
        )
    elif pending and not deferred:
        record_event(db, run_id, key, row, "detail_pending", job=job, detail_pending=True, detail_error=detail_error)


def _notice_absences(db: sqlite3.Connection, run_id: int, key: str, at: str, grace_minutes: int) -> None:
    ready = stamp(datetime.fromisoformat(at) - timedelta(minutes=grace_minutes))
    rows = db.execute(
        """
        SELECT * FROM job_observations o WHERE scope=? AND last_seen_run!=? AND state!='closed'
        AND NOT EXISTS (
            SELECT 1 FROM job_observations p WHERE p.job_id=o.job_id AND p.post_id=o.post_id
            AND p.last_seen_run>o.last_seen_run
        )
    """,
        (key, run_id),
    ).fetchall()
    for row in rows:
        if row["missing_since"] is None:
            kind = "missing"
        elif row["missing_since"] <= ready:
            kind = "closed"
        else:
            continue
        db.execute(
            "UPDATE job_observations SET state=?,missing_since=coalesce(missing_since,?) WHERE scope=? AND post_id=?",
            (kind, at, key, row["post_id"]),
        )
        record_event(db, run_id, key, row, kind)


def ingest_result(
    store: Store,
    run_id: int,
    spec: BoardSpec,
    result: FetchResult,
    now: datetime,
    *,
    identity_cache: IdentityCache | None = None,
) -> dict:
    db, key, at = store.db, scope_key(spec), stamp(now)
    with store.exclusive():
        entry = db.execute(
            "SELECT status,report FROM discovery_source_runs WHERE run_id=? AND scope=?", (run_id, key)
        ).fetchone()
        if entry is None:
            raise InvariantError("Unknown discovery source run")
        if entry["status"] != "running":
            return json.loads(entry["report"])
        source = db.execute("SELECT * FROM discovery_sources WHERE scope=?", (key,)).fetchone()
        report = {
            "provider": spec.provider,
            "board": spec.board,
            "company": spec.company or spec.board,
            "scope": key,
            "coverage_kind": "official_board",
            "status": result.status,
            "error": result.error,
            "retry_at": result.retry_at,
            "pages": result.pages,
            "received": result.received,
            "kept": 0,
            "detail_pending": 0,
            "detail_deferred": len(result.detail_deferred),
            "last_complete_at": source["last_complete_at"],
        }
        if result.status == "complete":
            # A later run may already have ingested this scope while an earlier network read was in flight.
            if (source["last_complete_run"] or 0) >= run_id:
                report["status"] = "superseded"
            else:
                identity = identity_cache.current() if identity_cache else Identity(store)
                if identity.unbound:
                    counts = Counter(link for job in result.jobs for link in identity.links(job))
                    identity.shared_links = {link for link, count in counts.items() if count > 1}
                for job in result.jobs:
                    _observe(
                        store,
                        identity,
                        run_id,
                        key,
                        job,
                        at,
                        source["last_complete_run"] is None,
                        result.detail_errors.get(job.id),
                        job.id in result.detail_deferred,
                        source["company"] or source["board"],
                    )
                if identity.conflicts:
                    report["identity_repair_required"] = len(identity.conflicts)
                _notice_absences(db, run_id, key, at, store.settings.discovery.missing_grace_minutes)
                db.execute(
                    "UPDATE discovery_sources SET last_complete_run=?,last_complete_at=? WHERE scope=?",
                    (run_id, at, key),
                )
                pending_count = db.execute(
                    "SELECT count(*) FROM job_observations WHERE scope=? AND last_seen_run=? AND detail_pending=1",
                    (key, run_id),
                ).fetchone()[0]
                report.update(kept=len(result.jobs), last_complete_at=at, detail_pending=pending_count)
        db.execute(
            "UPDATE discovery_source_runs SET status=?,report=? WHERE run_id=? AND scope=?",
            (report["status"], json.dumps(report), run_id, key),
        )
        if identity_cache and report["status"] == "complete":
            identity_cache.completed_source()
        return report


def finish_run(store: Store, run_id: int, now: datetime) -> None:
    with store.exclusive():
        if store.db.execute(
            "SELECT 1 FROM discovery_source_runs WHERE run_id=? AND status='running'", (run_id,)
        ).fetchone():
            raise InvariantError("Discovery run still has unfinished sources")
        store.db.execute(
            "UPDATE discovery_runs SET finished_at=? WHERE id=? AND finished_at IS NULL", (stamp(now), run_id)
        )


def discovery_status(db: sqlite3.Connection, run_id: int | None = None) -> dict:
    if not installed(db):
        return {"status": "not_run", "sources": [], "events": []}
    _check_version(db)
    run = db.execute(
        "SELECT * FROM discovery_runs WHERE id=? OR ? IS NULL ORDER BY id DESC LIMIT 1", (run_id, run_id)
    ).fetchone()
    if run is None:
        return {"status": "not_run", "sources": [], "events": []}
    sources = [
        json.loads(row["report"]) if row["report"] else {key: row[key] for key in row.keys() if key != "report"}
        for row in db.execute(
            """
            SELECT r.report,r.status,r.scope,s.provider,s.board,s.company FROM discovery_source_runs r
            JOIN discovery_sources s USING (scope) WHERE r.run_id=? ORDER BY r.ordinal
        """,
            (run["id"],),
        )
    ]
    events = [
        json.loads(row["data"]) | {"scope": row["scope"]}
        for row in db.execute("SELECT * FROM discovery_events WHERE run_id=? ORDER BY rowid", (run["id"],))
    ]
    statuses = {source["status"] for source in sources}
    if run["finished_at"] is None:
        status = "running"
    elif not statuses - {"superseded"}:
        status = "skipped"
    elif statuses == {"complete"}:
        status = "success"
    else:
        status = "partial" if "complete" in statuses else "failed"
    return {
        "status": status,
        "run_id": run["id"],
        "started_at": run["started_at"],
        "finished_at": run["finished_at"],
        "sources": sources,
        "events": events,
    }
