"""Compare independent, locally curated holdout evidence with the discovery ledger."""

from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from pathlib import Path
from sqlite3 import Row, connect
from typing import Literal
from urllib.parse import parse_qsl, urlsplit

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from .config import Settings
from .discovery import _url
from .discovery_leads import PRIVATE_QUERY_KEYS, _official_ids
from .discovery_service import _source_file
from .discovery_store import _canonical_url
from .domain import InvariantError
from .source_catalog import ROLE_TITLES, STREAM_TERMS, Role


class AuditObservation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str
    company: str = Field(min_length=1, max_length=160)
    role_family: Role
    stream: Literal["new_grad", "intern", "broad"]
    source: str = Field(min_length=1, max_length=250)
    source_kind: str = Field(default="unknown", pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    observed_at: AwareDatetime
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


def read_audit(settings: Settings, filename: str) -> dict:
    settings.validate_storage_boundary()
    path = _source_file(Path(settings.storage.data_dir), filename)
    if path.suffix.lower() != ".json":
        raise InvariantError("Expected an independent audit sample in JSON format")
    with path.open("rb") as sample_file:
        payload = sample_file.read(8_000_001)
    if len(payload) > 8_000_000:
        raise InvariantError("Audit sample cannot exceed 8 MB")
    try:
        sample = AuditSample.model_validate_json(payload)
    except ValueError as error:
        # Avoid printing potentially private URL values from invalid input.
        from pydantic import ValidationError

        if isinstance(error, ValidationError):
            locations = ", ".join(".".join(map(str, issue["loc"])) for issue in error.errors(include_input=False)[:10])
            raise InvariantError(
                f"Independent audit sample failed schema validation: {locations or 'document'}"
            ) from error
        raise
    db_path = Path(settings.storage.db_path).resolve()
    if not db_path.exists():
        return _evaluate(sample, {})
    with closing(connect(f"{db_path.as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = Row
        db.execute("BEGIN")
        return _evaluate(sample, _official_ids(db))
