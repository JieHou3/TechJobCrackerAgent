"""Read-only cumulative coverage plan. Never edits a live catalog."""

from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from sqlite3 import connect
from zoneinfo import ZoneInfo

from .discovery_coverage import read_coverage
from .discovery_schedule import capacity_preview
from .discovery_service import _source_file
from .discovery_store import installed
from .source_catalog import ROLE_TITLES, load_catalog, plan_queries


def batches(control, pool):
    selected = [s for s in control.sources if s.to_board()]
    companies = {s.company_id for s in selected}
    boards = {(s.provider, s.board.casefold()) for s in selected}
    result = [selected.copy()]
    candidates = [s for s in pool.sources if s.to_board()]
    for s in candidates:
        key = (s.provider, s.board.casefold())
        if key in boards or s.company_id in companies:
            continue
        selected.append(s)
        boards.add(key)
        companies.add(s.company_id)
        if len(companies) in {80, 120}:
            result.append(selected.copy())
    if selected != result[-1]:
        result.append(selected)
    return result


def rotation(day):
    plan = plan_queries()
    return dict(
        day=day.isoformat(),
        states=plan["states_and_dc"][day.weekday() :: 7],
        fallbacks=plan["location_fallbacks"],
        executed=False,
    )


def blockers_for_ledger(db):
    errors = []
    if not installed(db):
        return ["no_ledger"]
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchone():
        errors.append("integrity")
    if db.execute("SELECT 1 FROM job_observations GROUP BY job_id HAVING count(DISTINCT post_id)>1 LIMIT 1").fetchone():
        errors.append("shared_identity")
    return errors


def expansion(settings, catalog, pool):
    settings.validate_storage_boundary()
    base = Path(settings.storage.data_dir)
    control = load_catalog(_source_file(base, catalog))
    cohorts = batches(control, load_catalog(_source_file(base, pool)))
    today = datetime.now(ZoneInfo(settings.discovery.schedule.timezone)).date()
    history = read_coverage(settings, catalog, day=today - timedelta(days=1))
    costs = capacity_preview(settings, [(s.to_board(), s.interval_minutes, s.priority == "high") for s in cohorts[-1]])
    stages = []
    policy = settings.discovery.schedule
    for batch in cohorts:
        rows = costs["boards"][: len(batch)]
        peak = sum(r["seconds"] for r in rows)
        high = sum(r["seconds"] for r in rows if r["high"])
        unknown = sum(not r["measured"] for r in rows)
        stages.append(
            dict(
                companies=len({s.company_id for s in batch}),
                sources=[s.source_key for s in batch],
                by_family={role: len({s.company_id for s in batch if role in s.role_families}) for role in ROLE_TITLES},
                unknown=unknown,
                peak_seconds=peak,
                high_seconds=high,
                over_budget=peak > policy.budget_seconds or high > policy.priority_budget_seconds,
            )
        )
    path = Path(settings.storage.db_path).resolve()
    blockers = ["no_ledger"]
    if path.exists():
        with closing(connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            blockers = blockers_for_ledger(db)
    if len(stages) < 2:
        blockers.append("no_next_batch")
    current = stages[0]
    target = stages[min(1, len(stages) - 1)]
    if current["companies"] < 40:
        blockers.append("insufficient_control")
    if target["unknown"]:
        blockers.append("unmeasured")
    if target["over_budget"]:
        blockers.append("over_budget")
    if not history["weekly_execution"]["passed"]:
        blockers.append("incomplete_history")
    if any(history["totals"][key] for key in ("failed", "incomplete", "paused", "deferred", "rate_limited")):
        blockers.append("source_unhealthy")
    return dict(
        stages=stages,
        ready=not blockers,
        blockers=blockers,
        installed=False,
        rotation=[rotation(today + timedelta(days=i)) for i in range(7)],
        baseline=history["weekly_execution"],
    )
