"""Bounded local nationwide keyword search. Never opens a job link."""

import json
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from sqlite3 import connect

from .discovery_eligibility import _location
from .discovery_roles import roles, terms
from .discovery_store import _canonical_url, installed, stamp
from .domain import InvariantError
from .source_catalog import plan_queries


def _read(db, start, end, items, checks):
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if installed(db):
        for post, url, seen, data in db.execute(
            """
            SELECT o.post_id,o.url,o.last_seen_at,v.data FROM job_observations o
            JOIN job_versions v USING(scope,post_id,version_hash)
            WHERE o.state='active' AND o.detail_pending=0 AND o.last_seen_at BETWEEN ? AND ?
            ORDER BY o.last_seen_at DESC,o.post_id""",
            (start, end),
        ):
            job = json.loads(data)
            items.append(
                dict(
                    path="official",
                    url=_canonical_url(url),
                    observed_at=seen,
                    post_id=post,
                    role_matches=roles(job["title"], job.get("description", "")),
                    title=job["title"],
                    company=job.get("company"),
                    location=job.get("location") or "",
                )
            )
    if "discovery_curated_snapshots" in tables:
        checked = {}
        if "discovery_topic_checks" in tables:
            checked = dict(
                db.execute(
                    """SELECT revision,max(checked_at) FROM discovery_topic_checks
            WHERE checked_at<=? AND outcome='unchanged' GROUP BY revision""",
                    (end,),
                )
            )
        for source, seen, revision, data in db.execute(
            """
            SELECT source,observed_at,revision,data FROM discovery_curated_snapshots s JOIN
            discovery_curated_observations o USING(snapshot_id) WHERE snapshot_id IN
            (SELECT max(snapshot_id) FROM discovery_curated_snapshots WHERE observed_at<=? GROUP BY source)
            ORDER BY observed_at DESC,o.url""",
            (end,),
        ):
            seen = max(seen, checked.get(revision, seen))
            if seen < start:
                continue
            job = json.loads(data)
            items.append(
                dict(
                    path="curated",
                    url=job["url"],
                    observed_at=seen,
                    post_id=None,
                    role_matches=roles(job["title"]),
                    title=job["title"],
                    company=job["company"],
                    location="; ".join(job["locations"]),
                    source=source,
                )
            )
    if "discovery_lead_checks" in tables:
        checks.update(
            db.execute(
                """SELECT query_cell,max(checked_at) FROM discovery_lead_checks
            WHERE checked_at BETWEEN ? AND ? GROUP BY query_cell""",
                (start, end),
            )
        )


def search(settings, *, limit, offset=0, now=None):
    settings.validate_storage_boundary()
    if not 1 <= limit <= 1000 or offset < 0:
        raise InvariantError("Use a positive limit up to 1000 and a nonnegative offset")
    now = now or datetime.now(UTC)
    plan = plan_queries()
    start = stamp(now - timedelta(hours=plan["aggregate_lookback_hours"]))
    end = stamp(now)
    items, checks = [], {}
    path = Path(settings.storage.db_path).resolve()
    if path.exists():
        with closing(connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            _read(db, start, end, items, checks)
    sources = {item.get("source") for item in items}
    candidates = []
    for item in items:
        evidence = []
        _location(evidence, item["location"], True)
        item["location_status"] = evidence[0]["status"]
        if item["location_status"] != "unmet":
            candidates.append(item)
    for cell in plan["cells"]:
        stream = terms(cell["stream_terms"]) if cell["stream_terms"] else None
        topic = {"intern": "internship", "new_grad": "new-grad"}.get(cell["stream"])
        paths = ["official"] if None in sources else []
        if topic in sources and topic or not topic and sources - {None}:
            paths.append("curated")
        matches = {}
        urls = {}
        for item in candidates:
            if topic and item.get("source") not in {None, topic}:
                continue
            if cell["role_family"] not in item["role_matches"]:
                continue
            if stream and not stream.search(item["title"]) and item.get("source") != topic:
                continue
            url = item["url"]
            key = item["post_id"] or (urls.get(url) if urls.get(url) else url)
            if item["post_id"]:
                urls[url] = key if urls.get(url, key) == key else None
            entry = matches.setdefault(key, item | {"paths": []})
            if item["path"] not in entry["paths"]:
                entry["paths"].append(item["path"])
        rows = sorted(matches.values(), key=lambda row: row["observed_at"], reverse=True)
        count = len(rows)
        hits = {path: sum(path in row["paths"] for row in rows) for path in sorted(paths)}
        cell.update(
            hits=hits,
            hit_paths=[key for key, count_for_path in hits.items() if count_for_path],
            status="searched_local" if paths else "not_run",
            paths=sorted(paths),
            manual_checked_at=checks.get(cell["id"]),
            total=count,
            rows=rows[offset : offset + limit],
            saturated=count > limit,
            splits=[dict(offset=i, limit=limit) for i in range(offset + limit, min(count, offset + limit * 5), limit)],
        )
    return dict(
        window=[start, end],
        basis="local_observation_not_posting",
        country="US",
        limit=limit,
        offset=offset,
        two_available=sum(len(c["paths"]) >= 2 for c in plan["cells"]),
        two_paths=sum(len(c["hit_paths"]) >= 2 for c in plan["cells"]),
        cells=plan["cells"],
    )
