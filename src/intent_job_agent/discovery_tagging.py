"""Read the current discovery tagging work without replacing historical job data."""

from __future__ import annotations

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
                ORDER BY last_seen_run DESC, detail_pending, scope, post_id) AS rank
            FROM job_observations o WHERE o.state='active' AND (? IS NULL OR o.job_id=?)
        )
        SELECT o.job_id,CASE WHEN o.detail_pending=0 THEN q.version_hash END AS version_hash,
               CASE WHEN o.detail_pending=0 THEN v.data END AS data,q.status
        FROM latest o
        LEFT JOIN analysis_queue q ON o.job_id=q.job_id AND o.version_hash=q.version_hash AND q.analyzer_version=?
        LEFT JOIN job_versions v ON v.scope=o.scope AND v.post_id=o.post_id AND v.version_hash=q.version_hash
        WHERE o.rank=1 AND (o.detail_pending=1 OR v.data IS NOT NULL)""",
        (job_id, job_id, ANALYZER_VERSION),
    )
    return {row["job_id"]: Current(row["version_hash"], row["data"], row["status"]) for row in rows}


def changed_jobs(store: Store, versions: dict[str, Current]) -> set[str]:
    tagged = store.tagged_ids()
    return {
        job_id
        for job_id, current in versions.items()
        if job_id in tagged and current.payload and current.version != _version(store.job(job_id))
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


def set_tags(store: Store, job_id: str, tags: list[str], expected: str | None) -> tuple[Job, dict]:
    with store.exclusive():
        stored = store.job(job_id)
        current = current_versions(store, job_id).get(job_id)
        if expected is not None and (current is None or expected != current.version):
            raise InvariantError("The job version changed. Re-read show_job before tagging again")
        if current and current.payload is None:
            raise InvariantError("Current job details are still pending")
        if current and current.status == "tagged" and current.version == _version(stored) and expected is not None:
            return stored, {"analysis_version": expected, "already_tagged": True}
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
        if current is None:
            return saved, {}
        store.db.execute(
            """UPDATE analysis_queue SET status='tagged'
               WHERE job_id=? AND version_hash=? AND analyzer_version=?""",
            (job_id, current.version, ANALYZER_VERSION),
        )
        return saved, {"analysis_version": current.version, "already_tagged": False}
