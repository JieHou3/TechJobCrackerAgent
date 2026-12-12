"""Import versioned public new-grad and internship leads without fetching applicant URLs."""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from sqlite3 import Connection, Row, connect
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlsplit

from .discovery import _url
from .discovery_leads import PRIVATE_QUERY_KEYS, _official_ids
from .discovery_service import _source_file
from .discovery_store import _canonical_url, stamp
from .domain import InvariantError

if TYPE_CHECKING:
    from .config import Settings
    from .store import Store

REPOS = {"new-grad": "New-Grad-Positions", "internship": "Summer2027-Internships"}
SNAPSHOT_PATH = ".github/scripts/listings.json"
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MAX_BYTES = 32 * 1024 * 1024
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS discovery_curated_snapshots (
        snapshot_id INTEGER PRIMARY KEY, source TEXT NOT NULL, revision TEXT NOT NULL,
        digest TEXT NOT NULL, observed_at TEXT NOT NULL, total INTEGER NOT NULL, rejected INTEGER NOT NULL,
        UNIQUE(source, revision)
    )""",
    """CREATE TABLE IF NOT EXISTS discovery_curated_observations (
        snapshot_id INTEGER NOT NULL REFERENCES discovery_curated_snapshots, url TEXT NOT NULL, data TEXT NOT NULL,
        PRIMARY KEY (snapshot_id, url)
    )""",
)


@dataclass(frozen=True)
class Snapshot:
    digest: str
    total: int
    rejected: int
    observations: list[dict]


def _text(row: dict, field: str, *, required: bool = False) -> str | None:
    value = row.get(field)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > 2048:
        raise ValueError(field)
    return value.strip()


def _list(row: dict, field: str) -> list[str]:
    value = row.get(field, [])
    if (
        not isinstance(value, list)
        or len(value) > 100
        or not all(isinstance(item, str) and 0 < len(item.strip()) <= 256 for item in value)
    ):
        raise ValueError(field)
    return [item.strip() for item in value]


def _observation(row: dict) -> dict:
    url = _url(_text(row, "url", required=True), "curated listing URL")
    if any(key.casefold() in PRIVATE_QUERY_KEYS for key, _ in parse_qsl(urlsplit(url).query)):
        raise ValueError("private listing URL")
    when = row.get("date_posted")
    if when is not None and (type(when) is not int or not 0 <= when <= 253402300799):
        raise ValueError("source posting timestamp")
    return {
        "url": _canonical_url(url),
        "source_id": _text(row, "id", required=True),
        "company": _text(row, "company_name", required=True),
        "title": _text(row, "title", required=True),
        "category": _text(row, "category"),
        "locations": _list(row, "locations"),
        "terms": _list(row, "terms"),
        "source_sponsorship": _text(row, "sponsorship"),
        "source_reported_at": stamp(EPOCH + timedelta(seconds=when)) if when else None,
    }


def parse_snapshot(path: Path) -> Snapshot:
    if path.suffix.casefold() != ".json":
        raise InvariantError("Expected a curated listings JSON file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    return parse_bytes(raw)


def parse_bytes(raw: bytes, *, strict_structure: bool = False) -> Snapshot:
    if len(raw) > MAX_BYTES:
        raise InvariantError("Curated listings exceed the 32 MiB file limit")
    try:
        rows = json.loads(raw)
    except (UnicodeError, ValueError) as error:
        raise InvariantError("Invalid curated listings JSON") from error
    if not isinstance(rows, list) or not rows:
        raise InvariantError("Expected a nonempty curated listings array")
    observations = []
    rejected = 0
    for row in rows:
        if (
            not isinstance(row, dict)
            or type(row.get("active")) is not bool
            or type(row.get("is_visible", True)) is not bool
        ):
            if strict_structure:
                raise InvariantError("Curated row schema changed")
            rejected += 1
        elif row["active"] and row.get("is_visible", True):
            try:
                observations.append(_observation(row))
            except ValueError:
                rejected += 1
    if rejected and not observations:
        raise InvariantError("No readable public listings in the supplied curated snapshot")
    return Snapshot(hashlib.sha256(raw).hexdigest(), len(rows), rejected, observations)


def _snapshot_url(source: str, revision: str) -> str:
    return f"https://github.com/SimplifyJobs/{REPOS[source]}/blob/{revision}/{SNAPSHOT_PATH}"


def _report(db: Connection, rows: list[Row], limit: int) -> dict:
    report = {"snapshots": [], "leads": []}
    official = _official_ids(db) if rows else {}
    for row in rows:
        snapshot = dict(row)
        del snapshot["snapshot_id"]
        snapshot["snapshot_url"] = _snapshot_url(row["source"], row["revision"])
        snapshot.update(leads=0, verified=0, ambiguous=0, needs_review=0)
        observations = db.execute(
            """SELECT url,data FROM discovery_curated_observations WHERE snapshot_id=?
               ORDER BY json_extract(data, '$.source_reported_at') DESC, url""",
            (row["snapshot_id"],),
        )
        for item in observations:
            candidates = official.get(item["url"], ())
            state = {1: "verified", 0: "needs_review"}.get(len(candidates), "ambiguous")
            snapshot["leads"] += 1
            snapshot[state] += 1
            if len(report["leads"]) < limit:
                report["leads"].append(
                    {
                        "source": row["source"],
                        "revision": row["revision"],
                        "observed_at": row["observed_at"],
                        "observation": json.loads(item["data"]),
                        "status": state,
                        "job_id": next(iter(candidates)) if state == "verified" else None,
                    }
                )
        report["snapshots"].append(snapshot)
    return report


def ingest(store: Store, source: str, revision: str, content: Snapshot, when: datetime) -> dict:
    revision = revision.lower()
    if source not in REPOS or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise InvariantError("Expected a supported curated source and a full Git commit SHA")
    db = store.db
    with store.exclusive():
        for statement in SCHEMA:
            db.execute(statement)
        inserted = bool(
            db.execute(
                """INSERT INTO discovery_curated_snapshots (source,revision,digest,observed_at,total,rejected)
                   VALUES (?,?,?,?,?,?) ON CONFLICT(source,revision) DO NOTHING""",
                (source, revision, content.digest, stamp(when), content.total, content.rejected),
            ).rowcount
        )
        entry = db.execute(
            "SELECT * FROM discovery_curated_snapshots WHERE source=? AND revision=?",
            (source, revision),
        ).fetchone()
        if entry["digest"] != content.digest:
            raise InvariantError("Snapshot contents disagree with the previously imported revision")
        if inserted:
            db.executemany(
                "INSERT OR IGNORE INTO discovery_curated_observations VALUES (?,?,?)",
                ((entry["snapshot_id"], value["url"], json.dumps(value)) for value in content.observations),
            )
        return {"inserted": inserted, "snapshot": _report(db, [entry], 0)["snapshots"][0]}


def status(db: Connection | None, source: str | None, limit: int) -> dict:
    if not 0 <= limit <= 10000:
        raise InvariantError("The lead limit must be between 0 and 10000")
    if (
        db is None
        or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='discovery_curated_snapshots'"
        ).fetchone()
    ):
        return {"snapshots": [], "leads": []}
    rows = db.execute(
        """SELECT * FROM discovery_curated_snapshots
           WHERE snapshot_id IN (
             SELECT max(snapshot_id) FROM discovery_curated_snapshots
             WHERE (? IS NULL OR source=?) GROUP BY source
           ) ORDER BY source""",
        (source, source),
    ).fetchall()
    return _report(db, rows, limit)


def import_configured(settings: Settings, source: str, revision: str, filename: str) -> dict:
    from .store import Store

    settings.validate_storage_boundary()
    content = parse_snapshot(_source_file(Path(settings.storage.data_dir), filename))
    store = Store(settings.storage.db_path, settings)
    with closing(store.db):
        return ingest(store, source, revision, content, datetime.now(UTC))


def read_curated(settings: Settings, source: str | None, limit: int) -> dict:
    settings.validate_storage_boundary()
    path = Path(settings.storage.db_path).resolve()
    if not path.exists():
        return status(None, source, limit)
    with closing(connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = Row
        db.execute("BEGIN")
        return status(db, source, limit)
