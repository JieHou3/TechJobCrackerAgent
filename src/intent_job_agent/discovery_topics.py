"""Opt-in, bounded public GitHub snapshot refresh inside an existing discovery tick."""

import re
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from sqlite3 import connect
from zoneinfo import ZoneInfo

import httpx

from .discovery_curated import MAX_BYTES, REPOS, SCHEMA, SNAPSHOT_PATH, ingest, parse_bytes
from .discovery_lock import collection_lock
from .discovery_service import BudgetExpired
from .discovery_store import stamp
from .domain import InvariantError
from .network_experience import ACTIVE, PENDING, Guard, Paused, parsed_response, request


@parsed_response
def _update(store, client, source, now):
    repo = "SimplifyJobs/" + REPOS[source]
    opts = dict(timeout=store.settings.discovery.timeout_seconds, follow_redirects=False)
    response = request(
        client,
        f"https://api.github.com/repos/{repo}/commits",
        params={"path": SNAPSHOT_PATH, "per_page": 1},
        max_bytes=1024 * 1024,
        **opts,
    )
    response.raise_for_status()
    head = response.json()[0]["sha"]
    if not isinstance(head, str) or not re.fullmatch("[a-f0-9]{40}", head):
        raise ValueError
    previous = store.db.execute(
        "SELECT revision FROM discovery_curated_snapshots WHERE source=? ORDER BY snapshot_id DESC LIMIT 1", (source,)
    ).fetchone()
    if previous and previous[0] == head:
        return "unchanged", head
    raw = request(
        client, f"https://raw.githubusercontent.com/{repo}/{head}/{SNAPSHOT_PATH}", max_bytes=MAX_BYTES, **opts
    )
    raw.raise_for_status()
    content = parse_bytes(raw.content, strict_structure=True)
    if content.rejected > store.settings.discovery.curated_max_rejection_fraction * (
        content.rejected + len(content.observations)
    ):
        raise ValueError
    if not ingest(store, source, head, content, now)["inserted"]:
        raise ValueError
    return "imported", head


REVIEWS = """CREATE TABLE IF NOT EXISTS discovery_topic_reviews(
    source TEXT, window TEXT, reviewed_at TEXT, PRIMARY KEY(source,window))"""


def review_pause(settings, source, window):
    settings.validate_storage_boundary()
    path = Path(settings.storage.db_path).resolve()
    if not path.is_file() or source not in REPOS or not re.fullmatch(r"\d{4}-\d{2}-\d{2}-[01]", window):
        raise InvariantError("Expected a recorded source and pause window")
    with collection_lock(path) as acquired:
        if not acquired:
            raise InvariantError("Discovery is busy")
        with closing(connect(path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if (
                not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='discovery_topic_checks'"
                ).fetchone()
                or not db.execute(
                    "SELECT 1 FROM discovery_topic_checks WHERE source=? AND window=? AND outcome='schema_paused'",
                    (source, window),
                ).fetchone()
            ):
                raise InvariantError("No matching schema pause")
            db.execute(REVIEWS)
            added = db.execute(
                "INSERT OR IGNORE INTO discovery_topic_reviews VALUES(?,?,?)",
                (source, window, stamp(datetime.now(UTC))),
            ).rowcount
            return dict(source=source, window=window, accepted=bool(added))


def refresh(store, client, now):
    from .discovery_schedule import business_slot

    config = store.settings.discovery
    if not config.curated_refresh or not business_slot(now, config.schedule):
        return {}
    store.settings.require_external("public curated discovery")
    local = now.astimezone(ZoneInfo(config.schedule.timezone))
    window = f"{local.date()}-{int(local.hour >= config.curated_second_hour)}"
    db = store.db
    with store.exclusive():
        db.execute(REVIEWS)
        for statement in SCHEMA:
            db.execute(statement)
        db.execute("""CREATE TABLE IF NOT EXISTS discovery_topic_checks(
            source TEXT,window TEXT,checked_at TEXT,outcome TEXT,revision TEXT,PRIMARY KEY(source,window))""")
    results = {}
    token = ACTIVE.set(Guard.local(Path(store.settings.storage.data_dir)))
    pending = PENDING.set(None)
    try:
        for source in REPOS:
            with store.exclusive():
                if db.execute(
                    """SELECT 1 FROM discovery_topic_checks c WHERE source=? AND outcome='schema_paused'
                    AND NOT EXISTS (SELECT 1 FROM discovery_topic_reviews r
                      WHERE r.source=c.source AND r.window=c.window)""",
                    (source,),
                ).fetchone():
                    results[source] = "schema_paused"
                    continue
                if not db.execute(
                    "INSERT OR IGNORE INTO discovery_topic_checks VALUES (?,?,?,'started',NULL)",
                    (source, window, stamp(now)),
                ).rowcount:
                    continue
            revision = None
            try:
                outcome, revision = _update(store, client, source, now)
            except Paused:
                outcome = "paused"
            except BudgetExpired:
                outcome = "budget"
            except httpx.HTTPError:
                outcome = "request_failed"
            except (ValueError, KeyError, IndexError, TypeError, RecursionError):
                outcome = "schema_paused"
            results[source] = outcome
            with store.exclusive():
                db.execute(
                    "UPDATE discovery_topic_checks SET outcome=?, revision=? WHERE source=? AND window=?",
                    (outcome, revision, source, window),
                )
    finally:
        PENDING.reset(pending)
        ACTIVE.reset(token)
    return results
