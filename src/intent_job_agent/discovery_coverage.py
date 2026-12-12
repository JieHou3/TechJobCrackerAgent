"""Offline reporting over official source runs and manual search checks."""

from __future__ import annotations

import json
from collections import Counter
from contextlib import closing
from datetime import UTC, date, datetime, time, timedelta
from html import escape
from pathlib import Path
from sqlite3 import Connection, Row, connect
from zoneinfo import ZoneInfo

from .config import DiscoverySchedule, Settings
from .discovery_latency import read_timings, summarize_timings
from .discovery_service import _configured_sources
from .discovery_store import installed, scope_key, stamp
from .discovery_timing import evidence, week
from .source_catalog import ROLE_TITLES, plan_queries


def _has_table(db: Connection, name: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _read_history(db: Connection, start: str, end: str, recent_start: str, zone: ZoneInfo) -> dict:
    latest = {}
    any_complete = set()
    events = {}
    timings = {}
    if installed(db):
        for row in db.execute(
            """SELECT s.scope,s.status,s.report,r.started_at FROM discovery_source_runs s
               JOIN discovery_runs r ON s.run_id=r.id
               WHERE r.started_at>=? AND r.started_at<? ORDER BY r.id""",
            (start, end),
        ):
            meta = json.loads(row["report"]) if row["report"] else {}
            latest[row["scope"]] = {
                "outcome": row["status"],
                "started_at": row["started_at"],
                **{key: meta.get(key) for key in ("received", "kept", "pages", "error", "retry_at")},
            }
            if row["status"] == "complete":
                any_complete.add(row["scope"])
        for row in db.execute(
            """SELECT e.scope,e.kind,count(*) AS n FROM discovery_events e JOIN discovery_runs r ON e.run_id=r.id
               WHERE r.started_at>=? AND r.started_at<? GROUP BY e.scope,e.kind""",
            (start, end),
        ):
            events.setdefault(row["scope"], Counter())[row["kind"]] = row["n"]
        timings = read_timings(db, start, end)
    checks = {}
    if _has_table(db, "discovery_lead_checks"):
        for row in db.execute(
            """SELECT * FROM discovery_lead_checks WHERE checked_at>=? AND checked_at<?
               ORDER BY checked_at""",
            (start, end),
        ):
            checks[row["query_cell"]] = dict(row)
    days = {}
    recorded_slots = set()
    if _has_table(db, "discovery_ticks"):
        for row in db.execute(
            "SELECT slot,state,missed_slots FROM discovery_ticks WHERE slot>=? AND slot<? ORDER BY slot",
            (recent_start, end),
        ):
            instant = datetime.fromisoformat(row["slot"]).astimezone(UTC)
            recorded_slots.add(instant)
            local_day = instant.astimezone(zone).date().isoformat()
            item = days.setdefault(local_day, {"slots": 0, "missed_slots": 0, "states": Counter()})
            item["slots"] += 1
            item["missed_slots"] += row["missed_slots"]
            item["states"][row["state"]] += 1
    return {
        "latest": latest,
        "complete": any_complete,
        "events": events,
        "checks": checks,
        "days": days,
        "timings": timings,
        "recorded_slots": recorded_slots,
    }


def _totals(sources: list[dict]) -> dict:
    counts = Counter(source["outcome"] for source in sources if source["configured"])
    return {
        "listed": len(sources),
        "configured": sum(counts.values()),
        "configured_companies": len({s["company_id"] for s in sources if s["configured"]}),
        "complete_companies": len({s["company_id"] for s in sources if s["outcome"] == "complete"}),
        "recorded": sum(counts.values()) - counts["not_run"],
        "complete": counts["complete"],
        "ever_complete_in_window": sum(source["ever_complete_in_window"] for source in sources),
        "incomplete": counts["incomplete"],
        "failed": counts["failed"],
        "paused": counts["paused"],
        "deferred": counts["deferred"],
        "rate_limited": sum(source.get("error") == "rate_limit" for source in sources),
        "not_run": counts["not_run"],
        "outcomes": dict(counts),
    }


def _planned_slots(day: date, policy: DiscoverySchedule, zone: ZoneInfo) -> set[datetime]:
    start = datetime.combine(day, time(policy.start_hour))
    slot_count = (policy.end_hour - policy.start_hour) * 2 + 1
    planned = set()
    for index in range(slot_count):
        wall = start + timedelta(minutes=30 * index)
        for fold in (0, 1):
            instant = wall.replace(tzinfo=zone, fold=fold).astimezone(UTC)
            if instant.astimezone(zone).replace(tzinfo=None) == wall:
                planned.add(instant)
    return planned


def _schedule_evidence(history: dict, day: date, clock: datetime, policy: DiscoverySchedule, zone: ZoneInfo) -> dict:
    timeline = []
    for offset in reversed(range(7)):
        local_day = day - timedelta(days=offset)
        planned = _planned_slots(local_day, policy, zone)
        elapsed = {slot for slot in planned if slot <= clock}
        recorded = elapsed & history["recorded_slots"]
        status = "not_started"
        if elapsed == planned and recorded == elapsed:
            status = "full_slots_logged"
        elif recorded:
            status = "partial"
        elif elapsed:
            status = "no_record"
        timeline.append(
            {
                "day": local_day.isoformat(),
                "planned_slots": len(planned),
                "elapsed_slots": len(elapsed),
                "recorded_elapsed_slots": len(recorded),
                "unrecorded_elapsed_slots": len(elapsed - recorded),
                "status": status,
            }
        )
    return {
        "target_days": 7,
        "observed_days": len(history["days"]),
        "days": history["days"],
        "full_window_days": sum(day["status"] == "full_slots_logged" for day in timeline),
        "timeline": timeline,
    }


def read_coverage(
    settings: Settings, catalog_file: str | None, day: date | None = None, *, as_of: datetime | None = None
) -> dict:
    boards, catalog, _ = _configured_sources(settings, catalog_file, allow_missing_boards=True)
    policy = settings.discovery.schedule
    zone = ZoneInfo(policy.timezone)
    clock = (as_of or datetime.now(UTC)).astimezone(zone)
    day = day or clock.date()
    start = stamp(datetime.combine(day, time.min, zone))
    end = stamp(datetime.combine(day + timedelta(days=1), time.min, zone))
    recent = stamp(datetime.combine(day - timedelta(days=6), time.min, zone))
    path = Path(settings.storage.db_path).resolve()
    intervals = {scope_key(b): policy.default_interval_minutes for b in boards}
    intervals.update({scope_key(b): s.interval_minutes for s in catalog.sources if (b := s.to_board()) is not None})
    events_by_tick = []
    history = {
        "latest": {},
        "complete": set(),
        "events": {},
        "checks": {},
        "days": {},
        "timings": {},
        "recorded_slots": set(),
    }
    if path.exists():
        with closing(connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
            db.row_factory = Row
            db.execute("BEGIN")
            history = _read_history(db, start, end, recent, zone)
            if _has_table(db, "discovery_ticks") and installed(db):
                events_by_tick = evidence(db, recent, end, intervals)

    def observed(scope: str | None) -> dict:
        return (
            {"outcome": "not_run" if scope else "not_configured", "received": None}
            | history["latest"].get(scope, {})
            | {"ever_complete_in_window": scope in history["complete"], "configured": scope is not None}
        )

    enabled = {(spec.provider, spec.board.casefold()): spec for spec in boards}
    used = set()
    sources = []
    for item in catalog.sources:
        selected = enabled.get((item.provider, item.board.casefold())) if item.to_board() is not None else None
        scope = scope_key(selected) if selected else None
        if scope:
            used.add(scope)
        sources.append(
            {
                "company": item.company,
                "company_id": item.company_id,
                "provider": item.provider,
                "board": item.board,
                "role_families": list(item.role_families),
                "verification": item.verification_status,
            }
            | observed(scope)
        )
    for spec in boards:
        if (scope := scope_key(spec)) not in used:
            sources.append(
                {
                    "company": spec.company or spec.board,
                    "company_id": (spec.company or spec.board).casefold(),
                    "provider": spec.provider,
                    "board": spec.board,
                    "role_families": [],
                    "verification": "legacy",
                }
                | observed(scope)
            )
    totals = _totals(sources)
    events = Counter()
    for board in boards:
        events.update(history["events"].get(scope_key(board), {}))
    if not totals["recorded"]:
        outcome = "not_run"
    elif totals["complete"] == totals["configured"]:
        outcome = "complete"
    elif totals["complete"]:
        outcome = "partial"
    elif totals["outcomes"].get("running"):
        outcome = "running"
    elif totals["failed"] or totals["incomplete"]:
        outcome = "failed"
    else:
        outcome = "waiting"
    plan = plan_queries()
    cells = [
        {
            "id": cell["id"],
            "role_family": cell["role_family"],
            "stream": cell["stream"],
            "status": "manual_checked" if cell["id"] in history["checks"] else "not_run",
            "checked": history["checks"].get(cell["id"]),
            "region": plan["country"],
            "lookback_hours": 24,
        }
        for cell in plan["cells"]
    ]
    return {
        "day": day.isoformat(),
        "timezone": str(zone),
        "window_utc": [start, end],
        "outcome": outcome,
        "totals": totals,
        "events": dict(events),
        "sources": sources,
        "by_provider": {
            provider: _totals([s for s in sources if s["provider"] == provider])
            for provider in sorted({s["provider"] for s in sources})
        },
        "by_role_family": {role: _totals([s for s in sources if role in s["role_families"]]) for role in ROLE_TITLES},
        "search_cells": cells,
        "planned_geographies": plan["states_and_dc"] + plan["location_fallbacks"],
        "publication_to_discovery": summarize_timings(history["timings"], {scope_key(board) for board in boards}),
        "weekly_execution": week(day, clock.astimezone(UTC), policy, intervals, events_by_tick),
        "schedule_evidence": _schedule_evidence(history, day, clock, policy, zone),
    }


def html_report(report: dict) -> str:
    def table(headers, rows):
        heading = "".join(f"<th>{escape(title)}</th>" for title in headers)
        body = "".join(
            "<tr>" + "".join(f"<td>{escape(str(value)) if value is not None else '—'}</td>" for value in row) + "</tr>"
            for row in rows
        )
        return f"<table><thead><tr>{heading}</tr></thead><tbody>{body}</tbody></table>"

    sources = table(
        ("Employer", "Provider", "Board", "Verification", "Latest outcome", "Received", "Error"),
        (
            [row[key] for key in ("company", "provider", "board", "verification", "outcome", "received")]
            + [row.get("error")]
            for row in report["sources"]
        ),
    )
    cells = table(
        ("Search cell", "Region", "Window (hours)", "Status", "Observed results"),
        (
            [
                row["id"],
                row["region"],
                row["lookback_hours"],
                row["status"],
                (row["checked"] or {}).get("observed_results"),
            ]
            for row in report["search_cells"]
        ),
    )
    timing = table(
        ("Cohort", "Observed", "Timed samples", "Median (minutes)", "P95 (minutes)"),
        (
            [key]
            + [
                report["publication_to_discovery"][key][field]
                for field in ("observed", "samples", "median_minutes", "p95_minutes")
            ]
            for key in ("new", "baseline")
        ),
    )
    runtime = table(
        ("Date", "Planned", "Elapsed", "Recorded", "No record", "State"),
        (
            [
                row[field]
                for field in (
                    "day",
                    "planned_slots",
                    "elapsed_slots",
                    "recorded_elapsed_slots",
                    "unrecorded_elapsed_slots",
                    "status",
                )
            ]
            for row in report["schedule_evidence"]["timeline"]
        ),
    )
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>Discovery coverage</title>'
        "<style>body{font:16px system-ui;margin:32px;color:#17263d;background:#f7f9fc}"
        "table{border-collapse:collapse;background:white;width:100%;margin-bottom:24px}"
        "th,td{text-align:left;border-bottom:1px solid #dae1ec;padding:8px}pre{white-space:pre-wrap}</style>"
        f"<h1>Discovery coverage · {escape(report['day'])}</h1>"
        f"<p>{escape(report['timezone'])} · {escape(report['outcome'])}</p>"
        f"<h2>Official sources</h2>{sources}<h2>Supplemental searches</h2>{cells}"
        f"<h2>Source-reported publication to discovery</h2>{timing}"
        f"<h2>Seven-day schedule evidence</h2>{runtime}"
        "<details><summary>Full report data</summary>"
        f"<pre>{escape(json.dumps(report, indent=2))}</pre></details></html>"
    )
