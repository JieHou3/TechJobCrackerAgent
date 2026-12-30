"""Clock-driven local polling with one latest-slot catch-up and explicit coverage gaps."""

from __future__ import annotations

import json
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from sqlite3 import Row, connect
from zoneinfo import ZoneInfo

import httpx

from . import discovery_store as ledger
from .boards import BoardSpec
from .config import DiscoverySchedule, Settings
from .discovery_lock import collection_lock
from .discovery_service import BudgetExpired, _collect_locked, _configured_sources, _utc_now
from .network_experience import FETCH_PREFLIGHT
from .store import Store

SCHEMA = """CREATE TABLE IF NOT EXISTS discovery_ticks (
    slot TEXT PRIMARY KEY, state TEXT NOT NULL, started_at TEXT NOT NULL,
    finished_at TEXT, missed_slots INTEGER NOT NULL, report TEXT
)"""
NEVER = datetime.min.replace(tzinfo=UTC)


def business_slot(now: datetime, policy: DiscoverySchedule) -> datetime | None:
    local = now.astimezone(ZoneInfo(policy.timezone))
    minute = local.hour * 60 + local.minute
    if not policy.start_hour * 60 <= minute <= policy.end_hour * 60:
        return None
    return local.replace(minute=(local.minute // 30) * 30, second=0, microsecond=0).astimezone(UTC)


def _missed_slots(previous: str | None, slot: datetime, policy: DiscoverySchedule) -> int:
    if previous is None:
        return 0
    tz = ZoneInfo(policy.timezone)
    before, after = datetime.fromisoformat(previous).astimezone(tz), slot.astimezone(tz)
    slots_per_day = (policy.end_hour - policy.start_hour) * 2 + 1
    slot_index_delta = (after.hour - before.hour) * 2 + after.minute // 30 - before.minute // 30
    return max(0, (after.date() - before.date()).days * slots_per_day + slot_index_delta - 1)


def _due_boards(store: Store, sources: list[tuple[BoardSpec, int, bool]], slot: datetime) -> list[BoardSpec]:
    attempts = {
        row["scope"]: row
        for row in store.db.execute(
            """WITH recent AS (
                SELECT s.scope,r.started_at,s.report,
                       row_number() OVER (PARTITION BY s.scope ORDER BY s.run_id DESC) AS rank
                FROM discovery_source_runs s JOIN discovery_runs r ON r.id=s.run_id
                WHERE s.status IN ('complete','failed','incomplete','paused') AND s.report IS NOT NULL
            ) SELECT scope,started_at,report FROM recent WHERE rank=1"""
        )
    }
    policy = store.settings.discovery.schedule
    local = slot.astimezone(ZoneInfo(policy.timezone))
    opening = local.replace(hour=policy.start_hour, minute=0, second=0, microsecond=0)
    due = []
    for spec, interval, high in sources:
        key = ledger.scope_key(spec)
        previous = attempts.get(key)
        deadline = NEVER
        if previous is not None:
            at = datetime.fromisoformat(previous["started_at"])
            # Time is bucketed at the same half-hour cadence as scheduler invocations.
            at -= timedelta(minutes=at.minute % 30, seconds=at.second, microseconds=at.microsecond)
            previous_local = at.astimezone(local.tzinfo)
            if previous_local.date() != local.date() or previous_local < opening:
                deadline = opening.astimezone(UTC)
            else:
                block = (previous_local - opening) // timedelta(minutes=interval)
                deadline = (opening + timedelta(minutes=(block + 1) * interval)).astimezone(UTC)
            retry_at = json.loads(previous["report"]).get("retry_at")
            if retry_at:
                deadline = max(deadline, datetime.fromisoformat(retry_at))
        if deadline <= slot:
            due.append((deadline, not high, key, spec))
    deferred = {
        r[0]
        for r in store.db.execute("""
        SELECT scope FROM discovery_source_runs WHERE status='deferred' AND run_id=(
          SELECT max(run_id) FROM discovery_source_runs)""")
    }
    ordered = sorted(due, key=lambda item: (item[1], item[0], item[2]))
    # Keep one overdue ordinary source near the front even under sustained priority load.
    for i, (deadline, normal, _, _) in enumerate(ordered):
        if normal and deadline < slot and i > 1:
            ordered.insert(1, ordered.pop(i))
            break
    delayed = [item for item in ordered if item[2] in deferred]
    if delayed:
        first = min(delayed, key=lambda item: item[:3])
        ordered.remove(first)
        ordered.insert(0, first)
    return [item[-1] for item in ordered]


def _recover_ticks(db, detected_at):
    """Caller holds both the process-scoped collector lock and the write transaction."""
    db.execute("""CREATE TABLE IF NOT EXISTS discovery_tick_interruptions (
        slot TEXT NOT NULL, started_at TEXT NOT NULL, detected_at TEXT NOT NULL, report TEXT
    )""")
    for row in db.execute("SELECT * FROM discovery_ticks WHERE state='running'").fetchall():
        report = json.loads(row["report"] or "{}")
        db.execute(
            "INSERT INTO discovery_tick_interruptions VALUES (?,?,?,?)",
            (row["slot"], row["started_at"], detected_at, row["report"]),
        )
        if report.get("status") == "running" and report.get("slot") == row["slot"]:
            run = report.get("run_id")
            if run is not None:
                db.execute(
                    """UPDATE discovery_source_runs SET status='interrupted'
                              WHERE run_id=? AND status='running'
                              AND EXISTS (SELECT 1 FROM discovery_runs WHERE id=? AND finished_at IS NULL)""",
                    (run, run),
                )
                db.execute(
                    "UPDATE discovery_runs SET finished_at=? WHERE id=? AND finished_at IS NULL", (detected_at, run)
                )
            report.update(status="interrupted", error="interruption_detected_cause_unknown")
        db.execute(
            """UPDATE discovery_ticks SET state='interrupted',finished_at=?,report=? WHERE slot=?""",
            (detected_at, json.dumps(report) if report else None, row["slot"]),
        )


def _begin_tick(store: Store, slot: datetime, now: datetime, initial: dict) -> int | None:
    key = ledger.stamp(slot)
    with store.exclusive():
        store.db.execute(SCHEMA)
        _recover_ticks(store.db, ledger.stamp(now))
        existing = store.db.execute("SELECT * FROM discovery_ticks WHERE slot=?", (key,)).fetchone()
        if existing and existing["state"] not in {"running", "interrupted"}:
            return None
        last = store.db.execute("SELECT max(slot) FROM discovery_ticks WHERE slot < ?", (key,)).fetchone()[0]
        missed = _missed_slots(last, slot, store.settings.discovery.schedule)
        store.db.execute(
            """INSERT INTO discovery_ticks VALUES (?,'running',?,NULL,?,?)
               ON CONFLICT(slot) DO UPDATE SET state='running',started_at=excluded.started_at,
               finished_at=NULL,report=excluded.report""",
            (key, ledger.stamp(now), missed, json.dumps(initial | dict(missed_slots=missed))),
        )
        return missed


class RequestBudget:
    def __init__(self, policy: DiscoverySchedule, monotonic, wait):
        self.policy = policy
        self.monotonic = monotonic
        self.wait = wait
        self.deadline = monotonic() + policy.budget_seconds
        self.host_times = {}

    def __call__(self, host):
        now = self.monotonic()
        remaining_gap = max(0, self.host_times.get(host, now) - now)
        if now + remaining_gap >= self.deadline:
            # Raised before the Guard reserves a network attempt.
            raise BudgetExpired
        if remaining_gap:
            self.wait(remaining_gap)
        self.host_times[host] = now + remaining_gap + self.policy.host_gap_seconds


def run_tick(
    store: Store,
    sources: list[tuple[BoardSpec, int, bool]],
    *,
    http_client: httpx.Client,
    clock=_utc_now,
    monotonic=time.monotonic,
    wait=time.sleep,
    runtime: dict | None = None,
) -> dict:
    store.settings.require_external("scheduled public job discovery")
    policy = store.settings.discovery.schedule
    now = clock()
    slot = business_slot(now, policy)
    if slot is None:
        return {"status": "outside_window"}
    key = ledger.stamp(slot)
    with collection_lock(store.path) as acquired:
        if not acquired:
            return {"status": "busy", "slot": key}
        ledger.migrate(store)
        initial = dict(slot=key, status="running")
        if runtime:
            initial.update(runtime=runtime, intervals={ledger.scope_key(b): i for b, i, _ in sources})
        missed = _begin_tick(store, slot, now, initial)
        if missed is None:
            return {"status": "duplicate_slot", "slot": key}
        boards = _due_boards(store, sources, slot)
        report = initial | {"missed_slots": missed, "due": len(boards), "deferred": 0, "status": "not_due"}
        high_keys = {ledger.scope_key(spec) for spec, _, high in sources if high}
        n_high = sum(ledger.scope_key(spec) in high_keys for spec in boards)
        report.update(due_high=n_high, due_regular=len(boards) - n_high)
        budget = RequestBudget(policy, monotonic, wait)
        if boards:
            token = FETCH_PREFLIGHT.set(budget)
            try:
                run = _collect_locked(store, boards, clock=clock, http_client=http_client, scheduled_slot=key)
            finally:
                FETCH_PREFLIGHT.reset(token)
            report.update(
                status=run["status"],
                run_id=run["run_id"],
                deferred=sum(
                    board["status"] == "deferred" or board["error"] == "tick_budget" for board in run["sources"]
                ),
            )
        if store.settings.discovery.curated_refresh:
            from .discovery_topics import refresh

            token = FETCH_PREFLIGHT.set(budget)
            try:
                report["curated"] = refresh(store, http_client, clock())
            finally:
                FETCH_PREFLIGHT.reset(token)
        with store.exclusive():
            store.db.execute(
                "UPDATE discovery_ticks SET state=?,finished_at=?,report=? WHERE slot=?",
                (report["status"], ledger.stamp(clock()), json.dumps(report), key),
            )
        return report


def configured_boards(settings: Settings, catalog_file: str | None) -> list[tuple[BoardSpec, int, bool]]:
    boards, catalog, _ = _configured_sources(settings, catalog_file, allow_missing_boards=bool(catalog_file))
    policies = {
        ledger.scope_key(board): (source.interval_minutes, source.priority == "high")
        for source in catalog.sources
        if (board := source.to_board()) is not None
    }
    return [
        (board, *policies.get(ledger.scope_key(board), (settings.discovery.schedule.default_interval_minutes, False)))
        for board in boards
    ]


def run_configured_tick(settings: Settings, catalog_file: str | None, *, runtime: dict | None = None) -> dict:
    settings.require_external("scheduled public job discovery")
    if business_slot(_utc_now(), settings.discovery.schedule) is None:
        return {"status": "outside_window"}
    sources = configured_boards(settings, catalog_file)
    store = Store(settings.storage.db_path, settings)
    with closing(store.db), httpx.Client() as client:
        return run_tick(store, sources, http_client=client, runtime=runtime)


def read_ticks(settings: Settings) -> list[dict]:
    settings.validate_storage_boundary()
    path = Path(settings.storage.db_path).resolve()
    if not path.exists():
        return []
    with closing(connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='discovery_ticks'").fetchone():
            return []
        db.row_factory = Row
        rows = db.execute("SELECT * FROM discovery_ticks ORDER BY slot DESC LIMIT 25")
        return [
            {name: row[name] for name in ("slot", "state", "started_at", "finished_at", "missed_slots")}
            | (json.loads(row["report"]) if row["report"] else {})
            for row in rows
        ]


def logged_tick(settings: Settings, catalog_file: str | None, expected: str | None = None) -> int:
    """Save the most recent scheduled task output without requiring a console."""
    from os import replace
    from tempfile import NamedTemporaryFile

    from pydantic import ValidationError

    from .domain import InvariantError

    settings.validate_storage_boundary()
    path = Path(settings.storage.db_path).resolve().with_suffix(".discovery-last-tick.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    runtime = {}
    try:
        import sys

        from .discovery_windows_task import runtime_info

        runtime = runtime_info(settings, catalog_file, Path(sys.executable)) | {"expected": expected}
        if not expected or runtime["fingerprint"] != expected:
            raise InvariantError("Scheduled runtime mismatch. Review the discovery task before collecting.")
        report = run_configured_tick(settings, catalog_file, runtime=runtime)
    except (InvariantError, OSError, ValueError, ValidationError) as error:
        report = {"status": "error", "error": str(error)}
    report.update(checked_at=ledger.stamp(_utc_now()))
    report["runtime"] = runtime
    temp = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".discovery-tick-", delete=False
        ) as output:
            temp = Path(output.name)
            json.dump(report, output)
        replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return {"error": 2, "partial": 3, "failed": 4}.get(report["status"], 0)


def capacity(sources, policy, costs):
    rows = []
    for board, period, high in sources:
        scope = ledger.scope_key(board)
        measured = costs.get(scope)
        rows.append(
            dict(
                scope=scope,
                board=board.board,
                interval_minutes=period,
                high=high,
                seconds=max(policy.host_gap_seconds, measured or 0),
                measured=measured is not None,
            )
        )
    total = sum(r["seconds"] for r in rows)
    priority = sum(r["seconds"] for r in rows if r["high"])
    over = total > policy.budget_seconds or priority > policy.priority_budget_seconds
    unknown = sum(not r["measured"] for r in rows)
    return dict(
        boards=rows,
        peak_seconds=total,
        priority_seconds=priority,
        unknown=unknown,
        status="over_budget" if over else "unmeasured" if unknown or not rows else "estimated_fit",
    )


def capacity_preview(settings, sources):
    costs = {}
    path = Path(settings.storage.db_path).resolve()
    if path.exists():
        with closing(connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            if ledger.installed(db):
                for scope, raw in db.execute("""
                SELECT scope,report FROM (
                    SELECT scope,report,row_number() OVER(PARTITION BY scope ORDER BY run_id DESC) n
                    FROM discovery_source_runs WHERE status='complete') WHERE n<=7"""):
                    data = json.loads(raw or "{}")
                    if data.get("committed_at") and data.get("fetch_started_at"):
                        seconds = (
                            datetime.fromisoformat(data["committed_at"])
                            - datetime.fromisoformat(data["fetch_started_at"])
                        ).total_seconds()
                        if seconds >= 0:
                            costs[scope] = max(costs.get(scope, 0), seconds)
    return capacity(sources, settings.discovery.schedule, costs)
