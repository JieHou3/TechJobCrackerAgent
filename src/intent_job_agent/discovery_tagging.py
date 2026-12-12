"""Read the current discovery tagging work without replacing historical job data."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

from .discovery_store import ANALYZER_VERSION, _version, installed
from .domain import InvariantError, Job

if TYPE_CHECKING:
    from .store import Store


@dataclass(frozen=True)
class Current:
    version: str | None
    payload: str | None
    status: str | None

    def job(self, job_id: str) -> Job:
        return Job.model_validate_json(self.payload).model_copy(update={"id": job_id, "tags": []})


def current_versions(store: Store, job_id: str | None = None) -> dict[str, Current]:
    if not installed(store.db):
        return {}
    rows = store.db.execute(
        """WITH latest AS (
            SELECT o.*, row_number() OVER (PARTITION BY job_id
                ORDER BY last_seen_run DESC, detail_pending, scope, post_id) AS rank,
                min(post_id) OVER (PARTITION BY job_id) != max(post_id) OVER (PARTITION BY job_id) AS conflict
            FROM job_observations o WHERE (? IS NULL OR o.job_id=?)
        )
        SELECT o.job_id,o.version_hash,v.data,q.status,
            CASE WHEN o.conflict THEN 'identity_review'
                 WHEN o.state != 'active' THEN o.state
                 WHEN o.detail_pending OR v.data IS NULL THEN 'detail_pending'
                 WHEN q.status IS NULL THEN 'queue_missing' END AS blocked
        FROM latest o
        LEFT JOIN analysis_queue q ON o.job_id=q.job_id AND o.version_hash=q.version_hash AND q.analyzer_version=?
        LEFT JOIN job_versions v ON v.scope=o.scope AND v.post_id=o.post_id AND v.version_hash=o.version_hash
        WHERE o.rank=1""",
        (job_id, job_id, ANALYZER_VERSION),
    )
    return {
        row["job_id"]: Current(None, None, row["blocked"])
        if row["blocked"]
        else Current(row["version_hash"], row["data"], row["status"])
        for row in rows
    }


def changed_jobs(store: Store, versions: dict[str, Current]) -> set[str]:
    tagged = store.tagged_ids()
    return {
        job_id
        for job_id, current in versions.items()
        if job_id in tagged and (current.payload is None or current.version != _version(store.job(job_id)))
    }


def candidates(store: Store, versions: dict[str, Current]) -> list[Job]:
    jobs = {job.id: job for job in store.untagged_jobs()}
    if not versions:
        return list(jobs.values())
    shown = store.shown_job_ids()
    tagged = store.tagged_ids()
    protected = set(store.tag_overrides()) | {
        job_id for job_id, entry in store.applications().items() if entry["status"] == "applied"
    }
    for job_id, current in versions.items():
        if current.payload is None or job_id in shown or job_id in protected:
            jobs.pop(job_id, None)
        elif job_id not in tagged or current.version != _version(store.job(job_id)):
            jobs[job_id] = current.job(job_id)
    return list(jobs.values())


def _now():
    return int(time.time())


def _has_claims(store):
    return store.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='discovery_claims'").fetchone()


def claim_batch(store, ranked, limit):
    """Atomically reserve current discovery versions. A reservation is not a model invocation."""
    with store.exclusive():
        store.db.execute("""CREATE TABLE IF NOT EXISTS discovery_claims(
            claim_id TEXT PRIMARY KEY, job_id TEXT NOT NULL, version TEXT NOT NULL,
            analyzer TEXT NOT NULL, started INTEGER NOT NULL, expires INTEGER NOT NULL,
            completed INTEGER)""")
        store.db.execute("""CREATE INDEX IF NOT EXISTS discovery_claim_version
            ON discovery_claims(job_id,version,analyzer,expires)""")
        now = _now()
        active = {
            (job, version)
            for job, version in store.db.execute(
                """SELECT job_id,version FROM discovery_claims WHERE analyzer=? AND completed IS NULL AND expires>?
            ORDER BY rowid""",
                (ANALYZER_VERSION, now),
            )
        }
        versions = current_versions(store)
        active = {job for job, version in active if job in versions and versions[job].version == version}
        remaining = store.settings.tagging.daily_budget - store.tagged_on(date.today().isoformat()) - len(active)
        tagged = store.tagged_ids()
        shown = store.shown_job_ids()
        listed = []
        claims = {}
        for job, pre in ranked:
            if len(listed) >= min(limit, remaining):
                break
            if job.id in active or job.id in shown:
                continue
            current = versions.get(job.id)
            if current:
                if not current.payload or current.version != _version(job):
                    continue
                if job.id in tagged and current.version == _version(store.job(job.id)):
                    continue
                token = uuid.uuid4().hex
                expires = now + store.settings.discovery.claim_seconds
                store.db.execute(
                    "INSERT INTO discovery_claims VALUES(?,?,?,?,?,?,NULL)",
                    (token, job.id, current.version, ANALYZER_VERSION, now, expires),
                )
                claims[job.id] = {"claim_id": token, "analysis_version": current.version, "expires_at": expires}
            elif job.id in tagged:
                continue
            listed.append((job, pre))
        return listed, claims


def _check_claim(store, job_id, current, claim_id, expected):
    row = None
    if current and _has_claims(store):
        row = store.db.execute(
            """SELECT claim_id FROM discovery_claims
            WHERE job_id=? AND version=? AND analyzer=? AND expires>? AND completed IS NULL
            ORDER BY rowid DESC LIMIT 1""",
            (job_id, current.version, ANALYZER_VERSION, _now()),
        ).fetchone()
    if (row and (row[0] != claim_id or expected is None)) or (claim_id is not None and not row):
        raise InvariantError("Missing, expired or superseded analysis claim")


def set_tags(
    store: Store, job_id: str, tags: list[str], expected: str | None, claim_id: str | None = None
) -> tuple[Job, dict]:
    with store.exclusive():
        stored = store.job(job_id)
        current = current_versions(store, job_id).get(job_id)
        if expected is not None and (current is None or expected != current.version):
            raise InvariantError("The job version changed. Re-read show_job before tagging again")
        if current and current.payload is None:
            raise InvariantError("Current job details are still pending")
        if current and current.status == "tagged" and current.version == _version(stored) and expected is not None:
            return stored, {"analysis_version": expected, "already_tagged": True}
        _check_claim(store, job_id, current, claim_id, expected)
        if current:
            if job_id in store.shown_job_ids():
                raise InvariantError(f"Job {job_id} was already shown; use a misread correction")
            if store.applications().get(job_id, {}).get("status") == "applied":
                raise InvariantError(f"Job {job_id} has already been applied to")
            if expected is None and current.version != _version(stored):
                raise InvariantError("The job version changed. Submit with the analysis_version from show_job")
        if store.tagged_on(date.today().isoformat()) >= store.settings.tagging.daily_budget:
            raise InvariantError("Today's tagging budget has been used")
        if current and current.version != _version(stored):
            store.untag(job_id)
            store.add_job(current.job(job_id))
        saved = store.set_job_tags(job_id, tags)
        if claim_id:
            store.db.execute("UPDATE discovery_claims SET completed=? WHERE claim_id=?", (_now(), claim_id))
        if current is None:
            return saved, {}
        store.db.execute(
            """UPDATE analysis_queue SET status='tagged'
               WHERE job_id=? AND version_hash=? AND analyzer_version=?""",
            (job_id, current.version, ANALYZER_VERSION),
        )
        return saved, {"analysis_version": current.version, "already_tagged": False}
