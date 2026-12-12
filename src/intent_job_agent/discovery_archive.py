"""Freeze an observed audit without mutating history or copying applicant data."""

import hashlib
import json
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from sqlite3 import Row, connect
from tempfile import mkdtemp

from .discovery_audit import AuditSample, Proof, Receipt, _evaluate, _payload, _stages
from .discovery_eligibility import RULE_VERSION, assess, load_facts
from .discovery_leads import _official_ids
from .discovery_store import ANALYZER_VERSION, _canonical_url, _version, installed
from .domain import InvariantError, Job


def _screen(db, sample, facts):
    events = {}
    for target in sample.observations:
        key = target.scope, target.post_id
        if key in events:
            continue
        current = db.execute(
            """
            SELECT o.version_hash,o.url,v.data,j.data AS canonical,t.job_id,q.status
            FROM job_observations o JOIN job_versions v USING(scope,post_id,version_hash)
            JOIN jobs j ON j.id=o.job_id
            LEFT JOIN tagged t ON t.job_id=o.job_id
            LEFT JOIN analysis_queue q ON q.job_id=o.job_id AND q.version_hash=o.version_hash
                AND q.analyzer_version=?
            WHERE o.scope=? AND o.post_id=? AND o.state='active' AND o.detail_pending=0""",
            (ANALYZER_VERSION, *key),
        ).fetchone()
        if not current:
            continue
        job = Job.model_validate_json(current["data"])
        if (
            job.id != target.post_id
            or _canonical_url(job.url) != target.url
            or _version(job) != current["version_hash"]
        ):
            continue
        decision = assess(job, facts)["status"]
        at = datetime.now(UTC)
        canonical = Job.model_validate_json(current["canonical"])
        ready = (
            decision != "excluded"
            and current["job_id"]
            and current["status"] == "tagged"
            and _version(canonical) == current["version_hash"]
            and _canonical_url(canonical.url) == target.url
        )
        events[key] = Receipt(
            scope=target.scope,
            post_id=target.post_id,
            version=current["version_hash"],
            screened_at=at,
            decision="retained" if decision == "potentially_eligible" else decision,
            reviewed_at=datetime.now(UTC) if ready else None,
        )
    return list(events.values())


def capture(settings, filename, facts_file=None):
    payload = _payload(settings, filename)
    try:
        sample = AuditSample.model_validate_json(payload)
    except ValueError:
        raise InvariantError("Invalid independent sample") from None
    if sample.cutoff is not None:
        raise InvariantError("Omit cutoff when capturing current evidence")
    now = datetime.now(UTC)
    if any(r.observed_at > now or not r.post_id or not r.scope or not r.location for r in sample.observations):
        raise InvariantError("Expected past observations with explicit scope, posting and location")
    base = Path(settings.storage.data_dir).resolve()
    facts = load_facts(settings, facts_file)
    path = Path(settings.storage.db_path).resolve()
    if not path.is_file():
        raise InvariantError("Missing ledger")
    with closing(connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = Row
        db.execute("BEGIN")
        if not installed(db):
            raise InvariantError("Missing discovery ledger")
        official = _official_ids(db)
        events = _screen(db, sample, facts)
        frozen = sample.model_copy(update={"cutoff": datetime.now(UTC)})
        raw = frozen.model_dump_json().encode()
        proof = Proof(sample_sha256=hashlib.sha256(raw).hexdigest(), collector=RULE_VERSION, events=events)
        report = _evaluate(frozen, official)
        stages = _stages(frozen, db, official, proof, settings.discovery.schedule)
        report["stages"] = stages
    parent = base / "discovery-audits"
    if parent.resolve() != parent or parent.is_symlink():
        raise InvariantError("Unsafe archive path")
    parent.mkdir(exist_ok=True)
    folder = Path(mkdtemp(prefix="audit-", dir=parent))
    manifest = dict(
        captured_at=frozen.cutoff.isoformat(),
        facts_fingerprint=facts.fingerprint,
        readiness="observed_at_capture_not_first_available",
        files={},
    )
    for name, content in {
        "input.json": payload,
        "sample.json": raw,
        "proof.json": proof.model_dump_json().encode(),
        "report.json": json.dumps(report, ensure_ascii=False).encode(),
    }.items():
        with (folder / name).open("xb") as out:
            out.write(content)
        manifest["files"][name] = hashlib.sha256(content).hexdigest()
    with (folder / "manifest.json").open("x", encoding="utf8") as out:
        json.dump(manifest, out)
    return {k: stages[k] for k in ("denominator", "saved", "screened", "reviewable")} | {
        "folder": folder.relative_to(base).as_posix()
    }
