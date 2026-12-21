"""Read-only Phase 1 evidence. A missing observation is never a successful check."""

import hashlib
import json
import re
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from sqlite3 import connect
from zoneinfo import ZoneInfo

from .discovery_coverage import read_coverage
from .discovery_expansion import blockers_for_ledger
from .discovery_matrix import search
from .domain import InvariantError
from .source_catalog import ROLE_TITLES


def duplicates(keys):
    return dict(
        rows=len(keys),
        extra=len(keys) - len(set(keys)),
        fraction=(len(keys) - len(set(keys))) / len(keys) if keys else None,
    )


def _load(settings, folder):
    if not re.fullmatch(r"discovery-audits/audit-[a-z0-9_]+", folder):
        raise InvariantError("Invalid local evidence folder")
    base = Path(settings.storage.data_dir).resolve() / folder

    def read(name):
        path = base / name
        if (
            path.resolve() != path
            or not path.is_file()
            or path.stat().st_nlink != 1
            or path.stat().st_size > 128 * 1024 * 1024
        ):
            raise InvariantError("Missing or unsafe evidence file")
        return path.read_bytes()

    try:
        manifest = json.loads(read("manifest.json"))
        for name in ("sample.json", "proof.json", "input.json", "report.json"):
            raw = read(name)
            if hashlib.sha256(raw).hexdigest() != manifest["files"][name]:
                raise ValueError
        report = json.loads(raw)
        stages = report["stages"]
        entries = {r["post_id"]: r for r in stages["records"]}
        meta = {
            r["post_id"]: r
            for item in report["records"]
            for r in item["observations"]
            if r["post_id"] in entries and r["verified_open"] and r["in_scope"]
        }
        if set(entries) != set(meta) or len(entries) != stages["denominator"]:
            raise ValueError
        by_role = {}
        for role in ROLE_TITLES:
            rows = [entries[key] for key, r in meta.items() if r["role_family"] == role]
            saved = sum(r["saved"] for r in rows)
            by_role[role] = dict(total=len(rows), saved=saved, recall=saved / len(rows) if rows else None)
        streams = Counter(r["stream"] for r in meta.values())
        companies = {" ".join(r["company"].casefold().split()) for r in meta.values()}
        kinds = {r["source_kind"] for r in meta.values()} - {"unknown"}
        sufficient = (
            len(entries) >= 120
            and all(r["total"] >= 25 for r in by_role.values())
            and min(streams["intern"], streams["new_grad"]) >= 40
            and len(companies) >= 30
            and len(kinds) >= 4
        )
        return dict(
            cutoff=stages["cutoff"],
            sufficient=sufficient,
            total=len(entries),
            by_role=by_role,
            recall=stages["saved_fraction"],
            reviewable=stages["reviewable_fraction"],
            losses=stages["losses"],
            latency=stages["latency"],
            streams=dict(streams),
            companies=len(companies),
            sources=len(kinds),
        ), meta
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise InvariantError("Invalid audit archive or checksum") from None


def compare(settings, a, b):
    settings.validate_storage_boundary()
    first, left = _load(settings, a) if a else (None, {})
    second, right = _load(settings, b) if b else (None, {})
    urls = {r["url"] for r in left.values()}
    overlap = sum(k in left or r["url"] in urls for k, r in right.items())
    return dict(
        a=first,
        b=second,
        overlap=overlap,
        independent_candidates=bool(left and right and not overlap and first["cutoff"] < second["cutoff"]),
    )


def readiness(settings, catalog, a=None, b=None):
    reports = compare(settings, a, b)
    schedule = settings.discovery.schedule
    now = datetime.now(ZoneInfo(schedule.timezone))
    day = now.date() - timedelta(days=int(now.hour * 60 + now.minute < schedule.end_hour * 60 + 30))
    coverage = read_coverage(settings, catalog, day=day)
    matrix = search(settings, limit=1)
    history = coverage["weekly_execution"]
    missing = []
    if not history["passed"]:
        missing.append("seven_days")
    if coverage["totals"]["complete_companies"] < 200 or any(
        group["complete_companies"] < 40 for group in coverage["by_role_family"].values()
    ):
        missing.append("employers")
    if matrix["two_paths"] < 12:
        missing.append("second_search_path")
    if not reports["independent_candidates"] or not all(r["sufficient"] for r in (reports["a"], reports["b"])):
        missing.append("holdouts")
    last = reports["b"]
    if not last or (last["recall"] or 0) < 0.95 or any((r["recall"] or 0) < 0.9 for r in last["by_role"].values()):
        missing.append("recall")
    if not last or not last["total"] or last["losses"].get("excluded") or last["losses"].get("screen_unknown"):
        missing.append("false_exclusions")
    for name, target in (("high", 45), ("normal", 150)):
        group = last["latency"][name] if last else None
        if (
            not group
            or group["samples"] < 30
            or group["p95_seconds"] > target * 60
            or (group["timely_fraction"] or 0) < 0.95
        ):
            missing.append(name + "_latency")
    path = Path(settings.storage.db_path).resolve()
    keys = []
    if path.is_file():
        with closing(connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            missing.extend(blockers_for_ledger(db))
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='selections'").fetchone():
                keys = [
                    row[0]
                    for row in db.execute(
                        "SELECT job_id FROM selections WHERE day BETWEEN ? AND ?",
                        ((day - timedelta(days=6)).isoformat(), day.isoformat()),
                    )
                ]
    else:
        missing.append("no_ledger")
    duplicate = duplicates(keys)
    if not keys or duplicate["fraction"] > 0.01:
        missing.append("duplicates")
    manual = ["independent_sample_origin", "geographic_checks", "unchanged_model_invocations"]
    return dict(
        through=day.isoformat(),
        weekly=history,
        holdouts=reports,
        duplicates=duplicate,
        employers=coverage["totals"],
        two_paths=matrix["two_paths"],
        two_available=matrix["two_available"],
        local_hits={c["id"]: c["hits"] for c in matrix["cells"]},
        missing=missing,
        manual_verification=manual,
        automated_checks_passed=not missing,
        passed=not (missing or manual),
    )
