"""Offline LinkedIn leads. A link alone is separate from a verified official posting."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path
from sqlite3 import Connection, Row, connect
from typing import TYPE_CHECKING, Literal
from urllib.parse import parse_qsl, urlsplit

import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, field_validator

from .discovery import _url
from .discovery_store import _canonical_url, installed, stamp
from .domain import InvariantError
from .source_catalog import ROLE_TITLES, STREAM_TERMS

if TYPE_CHECKING:
    from .config import Settings
    from .store import Store

LINKEDIN_HOSTS = {"linkedin.com", "www.linkedin.com"}
POST_PATH = re.compile(r"/jobs/view/(?:[A-Za-z0-9_-]*-)?([0-9]{3,24})/?")
LINK_IN_TEXT = re.compile(r"https://(?:www\.)?linkedin\.com/jobs/view/[A-Za-z0-9_/-]+", re.IGNORECASE)
QUERY_CELLS = {f"{role}.{stream}" for role in ROLE_TITLES for stream in STREAM_TERMS}
PRIVATE_QUERY_KEYS = {"token", "access_token", "email", "password", "sessionid", "session_id", "auth"}
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS discovery_lead_observations (
        lead_id TEXT NOT NULL, evidence_id TEXT PRIMARY KEY, data TEXT NOT NULL,
        first_observed_at TEXT NOT NULL, last_observed_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS discovery_leads_by_post ON discovery_lead_observations (lead_id)",
    """CREATE TABLE IF NOT EXISTS discovery_lead_checks (
        query_cell TEXT NOT NULL, checked_at TEXT NOT NULL, observed_results INTEGER NOT NULL,
        PRIMARY KEY (query_cell, checked_at)
    )""",
)


def linkedin_id(link: str) -> str:
    try:
        url = urlsplit(_url(link, "LinkedIn jobs URL"))
    except ValueError:
        raise ValueError("Expected a public LinkedIn job posting URL") from None
    match = POST_PATH.fullmatch(url.path)
    if url.hostname not in LINKEDIN_HOSTS or match is None:
        raise ValueError("Expected a public LinkedIn job posting URL")
    return match[1]


def _linkedin_url(job_id: str) -> str:
    return f"https://www.linkedin.com/jobs/view/{job_id}"


def _cell(value: str | None) -> str | None:
    if value is not None and value not in QUERY_CELLS:
        raise ValueError("Use a nationwide query cell from discovery plan")
    return value


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str
    channel: Literal["manual", "provided_alert"] = "manual"
    query_cell: str | None = None
    observed_at: AwareDatetime | None = None
    source_reported_at: str | None = None
    official_url: str | None = None

    @property
    def job_post_id(self) -> str:
        return self.url.rsplit("/", 1)[-1]

    @field_validator("url")
    @classmethod
    def normalize_link(cls, value: str) -> str:
        return _linkedin_url(linkedin_id(value))

    @field_validator("query_cell")
    @classmethod
    def valid_cell(cls, value: str | None) -> str | None:
        return _cell(value)

    @field_validator("source_reported_at")
    @classmethod
    def source_time(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            if len(value) == 10:
                return date.fromisoformat(value).isoformat()
            time = datetime.fromisoformat(value)
            if time.utcoffset() is not None:
                return stamp(time)
        except ValueError:
            pass
        raise ValueError("Use an ISO date or a timestamp with timezone for source-reported time")

    @field_validator("official_url")
    @classmethod
    def official_hint(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            normalized = _canonical_url(_url(value, "official URL hint"))
        except ValueError:
            raise ValueError("Expected a public official URL hint") from None
        url = urlsplit(normalized)
        if url.hostname in LINKEDIN_HOSTS or any(
            key.casefold() in PRIVATE_QUERY_KEYS for key, _ in parse_qsl(url.query, keep_blank_values=True)
        ):
            raise ValueError("Expected a public official posting URL without credential parameters")
        return normalized


class ManualCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    query_cell: str
    checked_at: AwareDatetime
    observed_results: int = Field(ge=0)

    @field_validator("query_cell")
    @classmethod
    def valid_cell(cls, value: str) -> str:
        _cell(value)
        return value


class LeadFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    observations: list[Observation] = Field(default_factory=list, max_length=10000)
    checks: list[ManualCheck] = Field(default_factory=list, max_length=10000)


def parse_file(path: Path) -> LeadFile:
    if path.suffix.casefold() not in {".txt", ".yaml", ".yml", ".json"}:
        raise InvariantError("Use a local TXT, YAML or JSON lead file")
    if path.stat().st_size > 1_000_000:
        raise InvariantError("Lead file exceeds 1 MB")
    try:
        content = path.read_text(encoding="utf-8-sig")
        if path.suffix.casefold() == ".txt":
            raw = {"observations": [{"url": match} for match in LINK_IN_TEXT.findall(content)]}
        elif path.suffix.casefold() == ".json":
            raw = json.loads(content)
        else:
            raw = yaml.safe_load(content)
        data = LeadFile.model_validate(raw)
    except ValidationError as error:
        issue = error.errors(include_input=False)[0]
        fields = issue["loc"]
        where = f" row {fields[1] + 1}" if len(fields) > 1 and isinstance(fields[1], int) else ""
        raise InvariantError(f"Invalid lead file{where}: {issue['msg']}") from None
    except (ValueError, yaml.YAMLError):
        raise InvariantError("Invalid lead file encoding or syntax") from None
    if not data.observations and not data.checks:
        raise InvariantError("Lead file has no LinkedIn posting links or manual checks")
    return data


def ingest(
    store: Store, observations: list[Observation], when: datetime, *, checks: list[ManualCheck] | None = None
) -> dict:
    db = store.db
    new_observations = 0
    new_urls = []
    with store.exclusive():
        for statement in SCHEMA:
            db.execute(statement)
        for observation in observations:
            lead_id = observation.job_post_id
            known_lead = db.execute(
                "SELECT 1 FROM discovery_lead_observations WHERE lead_id=? LIMIT 1", (lead_id,)
            ).fetchone()
            if known_lead is None:
                new_urls.append(observation.url)
            evidence = observation.model_dump(mode="json", exclude={"observed_at"})
            raw = json.dumps(evidence, sort_keys=True)
            evidence_id = hashlib.sha256(raw.encode()).hexdigest()
            at = stamp(observation.observed_at or when)
            added = db.execute(
                "INSERT OR IGNORE INTO discovery_lead_observations VALUES (?,?,?,?,?)",
                (lead_id, evidence_id, raw, at, at),
            ).rowcount
            if not added:
                db.execute(
                    """UPDATE discovery_lead_observations SET first_observed_at=min(first_observed_at,?),
                       last_observed_at=max(last_observed_at,?) WHERE evidence_id=?""",
                    (at, at, evidence_id),
                )
            new_observations += added
        for check in checks or ():
            db.execute(
                "INSERT OR IGNORE INTO discovery_lead_checks VALUES (?,?,?)",
                (check.query_cell, stamp(check.checked_at), check.observed_results),
            )
        summary = status(db, limit=0)
    return {
        "new_leads": len(new_urls),
        "new_observations": new_observations,
        "new_urls": new_urls[:250],
        "known_leads": summary["known_leads"],
        "needs_review": summary["needs_review"],
        "verified": summary["verified"],
    }


def _official_ids(db: Connection) -> dict[str, set[str]]:
    out = defaultdict(set)
    if installed(db):
        for row in db.execute("SELECT url,job_id FROM discovery_job_links"):
            out[row["url"]].add(row["job_id"])
    return out


def status(db: Connection | None, limit: int = 250) -> dict:
    report = {"known_leads": 0, "needs_review": 0, "verified": 0, "leads": [], "coverage": {}, "manual_checks": []}
    if (
        db is None
        or db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='discovery_lead_observations'"
        ).fetchone()
        is None
    ):
        return report
    grouped = defaultdict(list)
    observed_cells = defaultdict(set)
    for row in db.execute("SELECT * FROM discovery_lead_observations ORDER BY first_observed_at,evidence_id"):
        evidence = json.loads(row["data"])
        raw_time = evidence["source_reported_at"]
        evidence["source_time_precision"] = None if raw_time is None else "day" if len(raw_time) == 10 else "timestamp"
        evidence["first_observed_at"] = row["first_observed_at"]
        evidence["last_observed_at"] = row["last_observed_at"]
        grouped[row["lead_id"]].append(evidence)
        if cell := evidence["query_cell"]:
            observed_cells[evidence["channel"], cell].add(row["lead_id"])
    official_ids = _official_ids(db)
    report["known_leads"] = len(grouped)
    for lead_id, evidence in grouped.items():
        confirmed = {job_id for entry in evidence for job_id in official_ids.get(entry["official_url"], ())}
        state = "verified" if len(confirmed) == 1 else "ambiguous" if len(confirmed) > 1 else "needs_review"
        report["verified" if state == "verified" else "needs_review"] += 1
        if len(report["leads"]) < limit:
            report["leads"].append(
                {
                    "linkedin_job_id": lead_id,
                    "url": _linkedin_url(lead_id),
                    "status": state,
                    "job_id": next(iter(confirmed)) if len(confirmed) == 1 else None,
                    "observations": evidence,
                }
            )
    for (channel, cell), found in sorted(observed_cells.items()):
        report["coverage"].setdefault(channel, {})[cell] = len(found)
    report["manual_checks"] = [
        dict(row) | {"date_filter": "Past 24 hours", "country": "US"}
        for row in db.execute("SELECT * FROM discovery_lead_checks ORDER BY checked_at DESC,query_cell LIMIT 250")
    ]
    return report


def import_configured(settings: Settings, filename: str) -> dict:
    from .discovery_service import _source_file
    from .store import Store

    settings.validate_storage_boundary()
    content = parse_file(_source_file(Path(settings.storage.data_dir), filename))
    store = Store(settings.storage.db_path, settings)
    with closing(store.db):
        return ingest(store, content.observations, datetime.now(UTC), checks=content.checks)


def read_leads(settings: Settings, limit: int) -> dict:
    if not 0 <= limit <= 10000:
        raise InvariantError("The lead limit must be between 0 and 10000")
    settings.validate_storage_boundary()
    path = Path(settings.storage.db_path).resolve()
    if not path.exists():
        return status(None)
    with closing(connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = Row
        db.execute("BEGIN")
        return status(db, limit)
