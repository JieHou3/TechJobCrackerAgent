"""Independent posting times and scheduled source opportunities."""

import json
import math
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


def delay(visible, saved, minutes, absent=None):
    if not visible or not saved:
        return {"status": "unknown"}
    if absent and (absent >= visible or saved < absent) or not absent and saved < visible:
        return {"status": "conflict"}
    low = max(0, (saved - visible).total_seconds())
    high = (saved - (absent or visible)).total_seconds()
    status = "on_time" if high <= minutes * 60 else "late" if low > minutes * 60 else "uncertain"
    return dict(status=status, min_seconds=low, max_seconds=high, exact=absent is None)


def classify(visible, saved, minutes, absent, cutoff, policy):
    if not visible:
        return {"status": "unknown"}
    if visible > cutoff or (absent and absent >= visible):
        return {"status": "conflict"}
    local = visible.astimezone(ZoneInfo(policy.timezone))
    if not policy.start_hour * 60 <= local.hour * 60 + local.minute <= policy.end_hour * 60:
        return {"status": "overnight"}
    if saved is None and cutoff - visible > timedelta(minutes=minutes):
        return {"status": "overdue_unconfirmed"}
    return delay(visible, saved, minutes, absent)


def summarize(records, priority):
    values = [r["delay"] for r in records if r["priority"] == priority]
    measured = [d for d in values if d["status"] not in {"overnight", "unknown", "conflict"}]
    seconds = sorted(d["max_seconds"] for d in values if d.get("exact"))
    return dict(
        total=len(values),
        eligible=len(measured),
        timely_fraction=sum(d["status"] == "on_time" for d in measured) / len(measured) if measured else None,
        statuses=dict(Counter(d["status"] for d in values)),
        samples=len(seconds),
        p95_seconds=seconds[math.ceil(0.95 * len(seconds)) - 1] if seconds else None,
        max_seconds=max(seconds, default=None),
    )


def week(day, now, policy, intervals, events):
    from .discovery_coverage import _planned_slots

    zone = ZoneInfo(policy.timezone)
    slots = {}
    for offset in range(7):
        for index, slot in enumerate(sorted(_planned_slots(day - timedelta(days=offset), policy, zone))):
            slots[slot] = {key for key, period in intervals.items() if (index * 30) % period == 0}
    planned = sum(map(len, slots.values()))
    versions = defaultdict(Counter)
    seen = set()
    for stamp, version, outcomes in events:
        instant = datetime.fromisoformat(stamp)
        if instant not in slots or instant in seen or instant > now:
            continue
        seen.add(instant)
        counts = versions[version]
        counts["ticks"] += 1
        for scope in slots[instant]:
            counts[outcomes.get(scope, "not_run")] += 1
    closed = now >= max(slots) + timedelta(minutes=30)
    for counts in versions.values():
        counts["missing"] = planned - counts["complete"]
        counts["fraction"] = counts["complete"] / planned if planned else None
    passed = bool(
        closed
        and planned
        and len(versions) == 1
        and "unknown" not in versions
        and next(iter(versions.values()))["fraction"] >= 0.95
    )
    return dict(
        planned_slots=len(slots),
        planned_sources=planned,
        elapsed_slots=sum(s <= now for s in slots),
        recorded_slots=len(seen),
        versions=dict(versions),
        closed=closed,
        passed=passed,
    )


def evidence(db, start, end, intervals):
    events = []
    archived = defaultdict(list)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='discovery_tick_interruptions'").fetchone():
        for slot, raw in db.execute(
            "SELECT slot,report FROM discovery_tick_interruptions WHERE slot>=? AND slot<?", (start, end)
        ):
            archived[slot].append(json.loads(raw or "{}"))
    for slot, raw in db.execute("SELECT slot,report FROM discovery_ticks WHERE slot>=? AND slot<?", (start, end)):
        tick = json.loads(raw or "{}")
        runtime = tick.get("runtime", {})
        fingerprint = runtime.get("fingerprint")
        if not fingerprint or fingerprint != runtime.get("expected") or tick.get("intervals") != intervals:
            fingerprint = "unknown"
        outcomes = dict(
            db.execute("SELECT scope,status FROM discovery_source_runs WHERE run_id=?", (tick.get("run_id"),))
        )
        for prior in archived[slot]:
            version = prior.get("runtime", {})
            if prior.get("intervals") != intervals or not (
                version.get("fingerprint") == version.get("expected") == fingerprint
            ):
                fingerprint = "unknown"
                break
            for (scope,) in db.execute(
                "SELECT scope FROM discovery_source_runs WHERE run_id=? AND status='complete'",
                (prior.get("run_id"),),
            ):
                outcomes[scope] = "complete"
        events.append((slot, fingerprint, outcomes))
    return events
