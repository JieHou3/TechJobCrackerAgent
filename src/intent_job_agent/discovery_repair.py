"""Read-only pilot inventory and optional unique SQLite snapshot for historical repair."""

import hashlib
import os
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from tempfile import mkstemp

from .config import Settings
from .discovery_store import SCHEMA_VERSION, _check_version, installed
from .domain import InvariantError


def _inventory(db: sqlite3.Connection) -> dict:
    if not installed(db):
        raise InvariantError("Missing discovery ledger")
    _check_version(db)
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchone():
        raise InvariantError("Database integrity check failed")
    members = defaultdict(set)
    states = Counter()
    missing = []
    providers = defaultdict(set)
    rows = db.execute("""
        SELECT o.job_id,o.post_id,o.scope,o.state,s.provider,s.board,
          v.data IS NOT NULL AND json_extract(v.data,'$.id')=o.post_id AS recoverable
        FROM job_observations o
        LEFT JOIN job_versions v USING(scope,post_id,version_hash)
        LEFT JOIN discovery_sources s USING(scope)
        ORDER BY o.job_id,o.post_id,o.scope""")
    for job, post, scope, state, provider, board, valid in rows:
        if not provider or not board:
            raise InvariantError("Missing source identity")
        members[job].add(post)
        providers[job].add((provider, board))
        states[state] += 1
        if not valid:
            missing.append({"scope": scope, "post_id": post})
    groups = {
        job: {"job_id": job, "post_ids": sorted(posts), "sources": sorted(providers[job]), "references": {}}
        for job, posts in members.items()
        if len(posts) > 1
    }
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    refs = ("labels", "tagged", "tag_overrides", "selections", "applications", "application_form_reviews")
    for table in refs:
        if table in tables:
            key = "json_extract(data,'$.job_id')" if table == "labels" else "job_id"
            for job, n in db.execute(f"SELECT {key},count(*) FROM {table} GROUP BY 1"):
                if job in groups:
                    groups[job]["references"][table] = n
    counts = {
        name: db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
        for name in (
            *refs,
            "jobs",
            "job_observations",
            "discovery_events",
            "job_versions",
            "analysis_queue",
            "discovery_job_links",
        )
        if name in tables
    }
    return {
        "schema": SCHEMA_VERSION,
        "last_run": db.execute("SELECT max(id) FROM discovery_runs").fetchone()[0],
        "states": dict(states),
        "postings": len(set().union(*members.values())),
        "counts": counts,
        "missing_versions": len(missing),
        "unresolved": missing,
        "groups": list(groups.values()),
        "affected_postings": sum(len(g["post_ids"]) for g in groups.values()),
    }


def repair_plan(settings: Settings, *, backup: bool = False) -> dict:
    settings.validate_storage_boundary()
    base = Path(settings.storage.data_dir).resolve()
    path = Path(settings.storage.db_path).resolve()
    if (
        base.name != "discovery-pilot"
        or path != base / "discovery.sqlite"
        or not path.is_file()
        or path.stat().st_nlink != 1
    ):
        raise InvariantError("Expected the isolated discovery pilot ledger")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        inventory = _inventory(db)
        report = inventory.copy()
        report["planner_digest"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        report["source_id"] = hashlib.sha256(path.as_uri().encode()).hexdigest()
        report["config_digest"] = hashlib.sha256(settings.discovery.model_dump_json().encode()).hexdigest()
        if backup:
            folder = base / "repair-snapshots"
            if folder.is_symlink() or folder.resolve() != folder or (folder.exists() and not folder.is_dir()):
                raise InvariantError("Invalid snapshot directory")
            folder.mkdir(exist_ok=True)
            fd, name = mkstemp(prefix="pilot-", suffix=".sqlite", dir=folder)
            os.close(fd)
            target = Path(name)
            try:
                with closing(sqlite3.connect(target)) as copy:
                    db.backup(copy)
                    if _inventory(copy) != inventory:
                        raise InvariantError("Snapshot inventory mismatch")
                with target.open("rb") as saved:
                    report["sha256"] = hashlib.file_digest(saved, "sha256").hexdigest()
                report["snapshot"] = target.relative_to(base).as_posix()
            except Exception:
                target.unlink(missing_ok=True)
                raise
        return report
