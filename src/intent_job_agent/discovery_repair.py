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


def _pilot_path(settings: Settings) -> Path:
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
    return path


def repair_plan(settings: Settings, *, backup: bool = False) -> dict:
    path = _pilot_path(settings)
    base = path.parent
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


def _split(db: sqlite3.Connection) -> int:
    """Only rebuild an isolated copy of a pristine, unreviewed discovery pilot."""
    from .discovery_store import ANALYZER_VERSION

    with db:
        db.execute("BEGIN IMMEDIATE")
        before = _inventory(db)
        if not before["groups"]:
            return 0
        allowed = {
            "jobs",
            "discovery_schema",
            "discovery_runs",
            "discovery_source_runs",
            "discovery_sources",
            "job_observations",
            "discovery_job_links",
            "job_versions",
            "analysis_queue",
            "discovery_events",
            "discovery_ticks",
            "discovery_tick_interruptions",
            "sqlite_sequence",
        }
        for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            if table not in allowed:
                quoted = table.replace('"', '""')
                if db.execute(f'SELECT 1 FROM "{quoted}" LIMIT 1').fetchone():
                    raise InvariantError("Pilot contains protected or unknown history. Manual reconciliation required")
        if (
            before["missing_versions"]
            or db.execute("""
            SELECT 1 FROM jobs WHERE json_array_length(data,'$.tags')>0
            UNION ALL SELECT 1 FROM analysis_queue WHERE status!='analysis_pending'
            UNION ALL SELECT 1 FROM job_observations GROUP BY post_id HAVING count(*)>1
            UNION ALL SELECT 1 FROM jobs j WHERE NOT EXISTS (
                SELECT 1 FROM job_observations o WHERE o.post_id=j.id AND o.job_id=j.id)
            UNION ALL SELECT 1 FROM job_observations o LEFT JOIN jobs j ON j.id=o.job_id
                WHERE j.id IS NULL LIMIT 1""").fetchone()
        ):
            raise InvariantError("Ambiguous ownership or incomplete version history")
        db.execute("""CREATE TABLE discovery_repair_map (
            scope TEXT, post_id TEXT, old_job_id TEXT, new_job_id TEXT, version_hash TEXT,
            reason TEXT, PRIMARY KEY(scope, post_id))""")
        db.execute("""INSERT INTO discovery_repair_map
            SELECT scope,post_id,job_id,post_id,version_hash,'shared_identity'
            FROM job_observations WHERE job_id!=post_id""")
        restored = db.execute("SELECT count(*) FROM discovery_repair_map").fetchone()[0]
        db.execute("""INSERT INTO jobs(id,data)
            SELECT m.new_job_id,v.data FROM discovery_repair_map m
            JOIN job_versions v USING(scope,post_id,version_hash)""")
        for table in ("job_observations", "discovery_job_links", "analysis_queue"):
            db.execute(f"""UPDATE {table} AS t SET job_id=m.new_job_id FROM discovery_repair_map m
                WHERE t.scope=m.scope AND t.post_id=m.post_id AND t.job_id=m.old_job_id""")
        db.execute(
            """INSERT INTO analysis_queue(job_id,version_hash,analyzer_version,scope,post_id,status)
            SELECT o.job_id,o.version_hash,?,o.scope,o.post_id,'analysis_pending'
            FROM job_observations o JOIN discovery_repair_map m ON o.scope=m.scope AND o.post_id=m.post_id
            WHERE o.state='active' AND o.detail_pending=0
            ON CONFLICT(job_id,version_hash,analyzer_version) DO NOTHING""",
            (ANALYZER_VERSION,),
        )
        for table in ("discovery_job_links", "analysis_queue"):
            if db.execute(f"""SELECT 1 FROM {table} t LEFT JOIN job_observations o
                USING(scope,post_id,job_id) WHERE o.job_id IS NULL LIMIT 1""").fetchone():
                raise InvariantError("Unresolved posting references")
        after = _inventory(db)
        if (
            after["groups"]
            or after["counts"]["jobs"] != before["counts"]["jobs"] + restored
            or after["postings"] != before["postings"]
            or after["states"] != before["states"]
            or any(
                after["counts"][key] != before["counts"][key]
                for key in ("discovery_events", "job_versions", "discovery_job_links", "job_observations")
            )
        ):
            raise InvariantError("Posting reconciliation failed")
        return restored


def build_copy(settings: Settings) -> dict:
    """Keep the original snapshot intact and never install the candidate."""
    report = repair_plan(settings, backup=True)
    base = Path(settings.storage.data_dir).resolve()
    source = base / report["snapshot"]
    fd, name = mkstemp(prefix="candidate-", suffix=".sqlite", dir=source.parent)
    os.close(fd)
    target = Path(name)
    try:
        with (
            closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src,
            closing(sqlite3.connect(target)) as db,
        ):
            src.backup(db)
            report["restored"] = _split(db)
            report["after"] = _inventory(db)
        with target.open("rb") as saved:
            report["candidate_sha256"] = hashlib.file_digest(saved, "sha256").hexdigest()
        report["candidate"] = target.relative_to(base).as_posix()
        report["installed"] = False
        return report
    except Exception:
        target.unlink(missing_ok=True)
        raise


def verify_copy(settings: Settings, candidate: str) -> dict:
    """Compare the candidate with later completed pilot sweeps. Never initiate network traffic."""
    import re

    base = Path(settings.storage.data_dir).resolve()
    if not re.fullmatch(r"repair-snapshots/candidate-[a-z0-9_]+\.sqlite", candidate or ""):
        raise InvariantError("Expected a repair candidate")
    path = base / candidate
    if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
        raise InvariantError("Invalid candidate file")
    live = _pilot_path(settings)
    with closing(sqlite3.connect(live.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("ATTACH DATABASE ? AS prior", (path.as_uri() + "?mode=ro",))
        db.execute("BEGIN")
        if not db.execute(
            "SELECT 1 FROM prior.sqlite_master WHERE type='table' AND name='discovery_repair_map'"
        ).fetchone():
            raise InvariantError("Missing candidate repair map")
        sources = []
        outcomes = Counter()
        for scope, board, provider, water in db.execute("""
            SELECT scope,board,provider,last_complete_run FROM prior.discovery_sources
            WHERE scope IN (SELECT scope FROM prior.discovery_repair_map)
            ORDER BY provider,board"""):
            row = db.execute(
                """SELECT max(s.run_id) FROM main.discovery_source_runs s
                JOIN main.discovery_runs r ON s.run_id=r.id
                JOIN main.discovery_sources d ON d.scope=s.scope AND d.last_complete_run=s.run_id
                WHERE s.scope=? AND s.run_id>? AND s.status='complete' AND r.finished_at IS NOT NULL""",
                (scope, water),
            ).fetchone()
            item = {"scope": scope, "board": board, "provider": provider, "baseline_run": water, "new_run": row[0]}
            sources.append(item)
            if row[0] is None:
                continue
            old = dict(db.execute("SELECT post_id,version_hash FROM prior.job_observations WHERE scope=?", (scope,)))
            counts = Counter()
            for post, version, state, pending in db.execute(
                "SELECT post_id,version_hash,state,detail_pending FROM main.job_observations WHERE scope=?", (scope,)
            ):
                if state != "active":
                    counts[state] += 1
                elif pending:
                    counts["pending"] += 1
                elif post not in old:
                    counts["new"] += 1
                elif old[post] != version:
                    counts["changed"] += 1
                else:
                    counts["unchanged"] += 1
            item["outcomes"] = dict(counts)
            outcomes.update(counts)
        return {
            "sources": sources,
            "waiting": sum(row["new_run"] is None for row in sources),
            "outcomes": dict(outcomes),
        }
