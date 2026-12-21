"""Publication timing based on immutable first-observation events."""

import json
import math
import re
from collections import Counter
from datetime import datetime
from sqlite3 import Connection
from statistics import median

ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
CLOCK = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")


def _timing(event: dict) -> float | str:
    value = event.get("original_published_at") or event.get("source_last_published_at")
    if not value:
        if event.get("source_posted_label"):
            return "relative_label"
        return "updated_only" if event.get("source_updated_at") else "missing"
    if ISO_DAY.fullmatch(value):
        return "date_only"
    if not CLOCK.match(value):
        return "invalid_timestamp"
    try:
        posted = datetime.fromisoformat(value)
        first = datetime.fromisoformat(event["first_seen_at"])
    except (TypeError, ValueError):
        return "invalid_timestamp"
    if posted.utcoffset() is None or first.utcoffset() is None:
        return "no_timezone"
    minutes = (first - posted).total_seconds() / 60
    return minutes if minutes >= 0 else "after_first_seen"


def read_timings(db: Connection, start: str, end: str) -> dict[str, dict[str, list]]:
    results: dict[str, dict[str, list]] = {}
    for row in db.execute(
        """SELECT scope, kind, data FROM discovery_events
           WHERE kind IN ('new', 'baseline')
             AND json_extract(data, '$.first_seen_at')>=?
             AND json_extract(data, '$.first_seen_at')<?""",
        (start, end),
    ):
        group = results.setdefault(row["scope"], {"new": [], "baseline": []})
        group[row["kind"]].append(_timing(json.loads(row["data"])))
    return results


def summarize_timings(records: dict[str, dict[str, list]], scopes: set[str]) -> dict:
    report = {}
    for cohort in ("baseline", "new"):
        values = [value for scope in scopes for value in records.get(scope, {}).get(cohort, ())]
        minutes = sorted(value for value in values if isinstance(value, float))
        n = len(minutes)
        report[cohort] = {
            "observed": len(values),
            "samples": n,
            "unusable": dict(sorted(Counter(value for value in values if isinstance(value, str)).items())),
            "median_minutes": round(median(minutes), 2) if n else None,
            "p95_minutes": round(minutes[math.ceil(n * 0.95) - 1], 2) if n else None,
        }
    return report | {
        "basis": "source_reported_publication_to_first_seen",
        "independently_observed_availability": False,
    }


def publication(db, scope, post, now):
    from .workbench_evidence import recent

    row = db.execute(
        """SELECT run_id,kind,data FROM discovery_events
        WHERE scope=? AND post_id=? AND kind IN ('new','baseline') ORDER BY run_id LIMIT 1""",
        (scope, post),
    ).fetchone()
    if not row:
        return None
    run, kind, data = row
    event = json.loads(data)

    def valid(field):
        stamp = event.get(field)
        if not isinstance(stamp, str) or not event.get("first_seen_at"):
            return None
        duration = _timing(dict(first_seen_at=event["first_seen_at"], original_published_at=stamp))
        return stamp if isinstance(duration, float) else None

    original = valid("original_published_at")
    previous = None
    if kind == "new":
        prior = db.execute(
            """SELECT json_extract(report,'$.last_complete_at') FROM discovery_source_runs
            WHERE scope=? AND status='complete' AND run_id<? ORDER BY run_id DESC LIMIT 1""",
            (scope, run),
        ).fetchone()
        if (
            prior
            and prior[0]
            and isinstance(
                _timing(dict(first_seen_at=event.get("first_seen_at"), original_published_at=prior[0])), float
            )
        ):
            previous = prior[0]
    return dict(
        original=original, last=valid("source_last_published_at"), previous=previous, recent=recent(original, now)
    )
