"""Compare independent, locally curated holdout evidence with the discovery ledger."""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
from pathlib import Path
from sqlite3 import Row, connect
from typing import Literal
from urllib.parse import parse_qsl, urlsplit

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from .config import Settings
from .discovery import _url
from .discovery_leads import PRIVATE_QUERY_KEYS, _official_ids
from .discovery_service import _source_file
from .discovery_store import _canonical_url, _version, installed
from .discovery_timing import classify, summarize
from .domain import InvariantError, Job
from .source_catalog import ROLE_TITLES, STREAM_TERMS, Role


class AuditObservation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str
    scope: str | None = None
    post_id: str | None = None
    location: str | None = None
    company: str = Field(min_length=1, max_length=160)
    role_family: Role
    stream: Literal["new_grad", "intern", "broad"]
    source: str = Field(min_length=1, max_length=250)
    source_kind: str = Field(default="unknown", pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    observed_at: AwareDatetime
    visible_at: AwareDatetime | None = None
    absent_at: AwareDatetime | None = None
    priority: Literal["high", "normal"] = "normal"
    verified_open: bool | None = Field(default=None, strict=True)
    in_scope: bool | None = Field(default=None, strict=True)
    evidence: str = Field(default="", max_length=1200)

    @field_validator("url")
    @classmethod
    def canonical_public_url(cls, value: str) -> str:
        value = _url(value, "holdout job URL")
        if not urlsplit(value).path.strip("/") or any(
            key.casefold() in PRIVATE_QUERY_KEYS for key, _ in parse_qsl(urlsplit(value).query)
        ):
            raise ValueError("Expected a public job URL without private query parameters")
        return _canonical_url(value)

    @model_validator(mode="after")
    def require_evidence(self) -> AuditObservation:
        if self.verified_open is True and self.in_scope is True and not self.evidence.strip():
            raise ValueError("Confirmed holdout rows require verification evidence")
        if not self.company.strip() or not self.source.strip():
            raise ValueError("Company and source are required")
        return self


class AuditSample(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cutoff: AwareDatetime | None = None
    observations: list[AuditObservation] = Field(max_length=5000)


def _evaluate(sample: AuditSample, official: dict[str, set[str]]) -> dict:
    grouped = defaultdict(list)
    for entry in sample.observations:
        grouped[entry.url].append(entry)
    counts = dict.fromkeys(("matched", "not_found", "ambiguous", "pending", "out_of_scope", "conflicting"), 0)
    roles = {role: {"denominator": 0, "matched": 0} for role in ROLE_TITLES}
    streams = {stream: {"denominator": 0, "matched": 0} for stream in STREAM_TERMS}
    companies, source_kinds = set(), set()
    outcomes = []
    for key, entries in sorted(grouped.items()):
        identifiers = sorted(official.get(key, ()))
        opinions = {(e.verified_open, e.in_scope, e.role_family, e.stream) for e in entries}
        row = entries[0]
        if len(opinions) > 1:
            outcome = "conflicting"
        elif row.verified_open is False or row.in_scope is False:
            outcome = "out_of_scope"
        elif row.verified_open is not True or row.in_scope is not True:
            outcome = "pending"
        else:
            outcome = "matched" if len(identifiers) == 1 else "ambiguous" if identifiers else "not_found"
            for group in (roles[row.role_family], streams[row.stream]):
                group["denominator"] += 1
                group["matched"] += outcome == "matched"
            companies.add(" ".join(row.company.casefold().split()))
            source_kinds.update(e.source_kind for e in entries if e.source_kind != "unknown")
        counts[outcome] += 1
        outcomes.append(
            {
                "url": key,
                "outcome": outcome,
                "matched_job_ids": identifiers,
                "observations": [e.model_dump(mode="json") for e in entries],
            }
        )
    denominator = counts["matched"] + counts["not_found"] + counts["ambiguous"]
    return {
        "counts": {"input": len(sample.observations), "unique_links": len(grouped), "denominator": denominator}
        | counts,
        "recall": counts["matched"] / denominator if denominator else None,
        "metric": "confirmed_sample_exact_link_match_fraction",
        "sample_target_met": (
            denominator >= 120
            and all(row["denominator"] >= 25 for row in roles.values())
            and all(streams[name]["denominator"] >= 40 for name in ("new_grad", "intern"))
            and len(companies) >= 30
            and len(source_kinds) >= 4
        ),
        "confirmed_companies": len(companies),
        "confirmed_source_kinds": sorted(source_kinds),
        "by_role": roles,
        "by_stream": streams,
        "records": outcomes,
    }


class Receipt(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_min_length=1)
    scope: str
    post_id: str
    version: str
    screened_at: AwareDatetime
    decision: Literal["retained", "excluded", "needs_review"]
    reviewed_at: AwareDatetime | None = None


class Proof(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sample_sha256: str
    collector: str = Field(pattern=r"^\S{1,100}$")
    events: list[Receipt] = Field(max_length=5000)


def _loss(row, observation, ids, cutoff, receipt):
    if not observation:
        return "unknown"
    if datetime.fromisoformat(observation["first_seen_at"]) > cutoff:
        return "late"
    if observation["newer"] or datetime.fromisoformat(observation["last_seen_at"]) > cutoff:
        return "unknown"
    if observation["state"] != "active":
        return observation["state"]
    if len(ids) > 1:
        return "ambiguous"
    if ids != {observation["job_id"]} or observation["merged"]:
        return "identity"
    if observation["detail_pending"] or not observation["data"]:
        return "version"
    job = Job.model_validate_json(observation["data"])
    if job.id != row.post_id or _version(job) != observation["version_hash"] or _canonical_url(job.url) != row.url:
        return "identity"
    if not row.location or job.location.casefold().strip() != row.location.casefold().strip():
        return "location"
    saved = datetime.fromisoformat(observation["committed"] or observation["observed_at"])
    if saved > cutoff:
        return "version"
    if not receipt or receipt.version != observation["version_hash"] or not saved <= receipt.screened_at <= cutoff:
        return "screen_unknown"
    if receipt.decision == "excluded":
        return "excluded"
    if not receipt.reviewed_at or not receipt.screened_at <= receipt.reviewed_at <= cutoff:
        return "review_unknown"
    return None


def _stages(sample, db, official, proof, policy):
    events = {(e.scope, e.post_id): e for e in proof.events} if proof else {}
    if proof and len(events) != len(proof.events):
        raise InvariantError("Duplicate audit receipts")
    groups = defaultdict(list)
    for row in sample.observations:
        if not row.post_id or not row.scope or not row.location or not row.location.strip():
            raise InvariantError("Frozen observations require scope, post_id and location")
        groups[row.post_id].append(row)
    records = []
    available = db is not None and installed(db)
    unresolved = 0
    for post, rows in groups.items():
        if not any(r.verified_open and r.in_scope and r.observed_at <= sample.cutoff for r in rows):
            unresolved += 1
            continue
        r = rows[0]
        obs = (
            db.execute(
                """
            SELECT o.*,v.data,v.observed_at,
            (SELECT json_extract(sr.report,'$.committed_at') FROM discovery_source_runs sr
             WHERE sr.scope=o.scope AND sr.status='complete'
             AND json_extract(sr.report,'$.last_complete_at')=v.observed_at ORDER BY sr.run_id LIMIT 1) committed,
            EXISTS(SELECT 1 FROM job_observations x WHERE x.job_id=o.job_id AND x.post_id!=o.post_id) merged,
            EXISTS(SELECT 1 FROM discovery_source_runs sr JOIN discovery_runs dr ON dr.id=sr.run_id
            WHERE sr.scope=o.scope AND (dr.finished_at IS NULL OR julianday(dr.finished_at)>julianday(?))) newer
            FROM job_observations o LEFT JOIN job_versions v USING(scope,post_id,version_hash)
            WHERE o.scope=? AND o.post_id=?""",
                (sample.cutoff.isoformat(), r.scope, post),
            ).fetchone()
            if available
            else None
        )
        receipt = events.get((r.scope, post))
        conflicting = any(
            (e.scope, e.url, e.location) != (r.scope, r.url, r.location)
            or (e.visible_at, e.absent_at, e.priority) != (r.visible_at, r.absent_at, r.priority)
            or not e.verified_open
            or not e.in_scope
            or e.observed_at > sample.cutoff
            for e in rows
        )
        loss = "conflicting" if conflicting else _loss(r, obs, official.get(r.url, set()), sample.cutoff, receipt)
        correct = loss in (None, "review_unknown", "screen_unknown", "excluded")
        committed = datetime.fromisoformat(obs["committed"]) if correct and obs["committed"] else None
        timing = classify(
            r.visible_at, committed, 45 if r.priority == "high" else 150, r.absent_at, sample.cutoff, policy
        )
        records.append(
            dict(
                post_id=post,
                scope=r.scope,
                url=r.url,
                loss=loss,
                delay=timing,
                review_delay_seconds=(receipt.reviewed_at - r.visible_at).total_seconds()
                if loss is None and r.visible_at and not r.absent_at and receipt.reviewed_at >= r.visible_at
                else None,
                priority=r.priority,
                committed_at=committed.isoformat() if committed else None,
                version=obs["version_hash"] if obs and loss != "unknown" else None,
                observed=bool(obs and datetime.fromisoformat(obs["first_seen_at"]) <= sample.cutoff),
                screened_at=receipt.screened_at.isoformat() if receipt else None,
                reviewable_at=receipt.reviewed_at.isoformat() if receipt and receipt.reviewed_at else None,
                saved=loss in (None, "review_unknown", "screen_unknown", "excluded"),
                screened=loss in (None, "review_unknown"),
                pending=loss in (None, "review_unknown") and receipt.decision == "needs_review",
                reviewable=loss is None,
            )
        )
    result = dict(
        latency={priority: summarize(records, priority) for priority in ("high", "normal")},
        losses=dict(Counter(r["loss"] for r in records if r["loss"])),
        denominator=len(records),
        unconfirmed_or_outside=unresolved,
        records=records,
        cutoff=sample.cutoff.isoformat(),
        collector=proof.collector if proof else None,
    )
    for key in ("observed", "saved", "screened", "pending", "reviewable"):
        result[key] = sum(r[key] for r in records)
        result[key + "_fraction"] = result[key] / len(records) if records else None
    return result


def _payload(settings, filename):
    settings.validate_storage_boundary()
    path = _source_file(Path(settings.storage.data_dir), filename)
    if path.suffix.lower() != ".json":
        raise InvariantError("Expected an independent audit sample in JSON format")
    with path.open("rb") as sample_file:
        payload = sample_file.read(8_000_001)
    if len(payload) > 8_000_000:
        raise InvariantError("Audit sample cannot exceed 8 MB")
    return payload


def read_audit(settings: Settings, filename: str, evidence: str | None = None) -> dict:
    payload = _payload(settings, filename)
    digest = hashlib.sha256(payload).hexdigest()
    try:
        sample = AuditSample.model_validate_json(payload)
        raw = _payload(settings, evidence) if evidence else None
        proof = Proof.model_validate_json(raw) if raw is not None else None
        if proof and (not sample.cutoff or proof.sample_sha256 != digest):
            raise InvariantError("Expected frozen cutoff and matching sample digest")
    except ValueError as error:
        # Avoid printing potentially private URL values from invalid input.
        from pydantic import ValidationError

        if isinstance(error, ValidationError):
            locations = ", ".join(".".join(map(str, issue["loc"])) for issue in error.errors(include_input=False)[:10])
            raise InvariantError(
                f"Independent audit sample failed schema validation: {locations or 'document'}"
            ) from error
        raise

    def evaluate(db):
        official = _official_ids(db) if db is not None else {}
        result = _evaluate(sample, official)
        if sample.cutoff:
            result["stages"] = _stages(sample, db, official, proof, settings.discovery.schedule) | {
                "sample_sha256": digest,
                "proof_sha256": hashlib.sha256(raw).hexdigest() if raw else None,
            }
        return result

    db_path = Path(settings.storage.db_path).resolve()
    if not db_path.exists():
        return evaluate(None)
    with closing(connect(f"{db_path.as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = Row
        db.execute("BEGIN")
        return evaluate(db)
