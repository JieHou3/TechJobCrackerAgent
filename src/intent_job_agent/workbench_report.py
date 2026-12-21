"""Local evidence and read-only material handoff."""

import argparse
import json
import math
import re
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from .workbench import connect, private
from .workbench_alerts import PACIFIC
from .workbench_review import statuses, validate_source


def handoff(state):
    from .workbench_evidence import current_evidence

    with closing(private(state)) as db:
        db.execute("BEGIN")
        origin = Path(db.execute("SELECT value FROM meta WHERE key='origin'").fetchone()[0])
        current = statuses(db)
        results = []
        with closing(connect(origin, True)) as src:
            src.execute("BEGIN")
            for row in db.execute("""SELECT r.*,c.run,c.scope FROM reviews r
                 JOIN cards c USING(post,version) JOIN evidence e USING(post,version)
                 WHERE action='prepare' AND e.priority!='excluded'
                 ORDER BY r.priority='high' DESC,r.seq"""):
                post = row["post"]
                if current[post]["action"] != "prepare" or current[post]["seq"] != row["seq"]:
                    continue
                refs = json.loads(row["refs"])
                if not all(re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", r) for r in refs):
                    continue
                try:
                    validate_source(src, post, row["version"], row["scope"], row["run"])
                except ValueError:
                    continue
                results.append(dict(post=post, version=row["version"], priority=row["priority"], refs=refs))
        return results if current_evidence(db, state) else []


def p95(values):
    return sorted(values)[math.ceil(len(values) * 0.95) - 1] if values else None


def _time(value):
    return datetime.fromisoformat(value).astimezone(PACIFIC)


def report(state, *, now=None):
    local = (now or datetime.now(PACIFIC)).astimezone(PACIFIC)
    through = local.date() - timedelta(days=int(local.hour < 20))
    required = [through - timedelta(days=i) for i in range(3)]
    with closing(private(state)) as db:
        db.execute("BEGIN")
        days = defaultdict(list)
        ok = defaultdict(set)
        unhealthy = Counter()
        online = []
        for at, condition in db.execute("SELECT at,condition FROM pulses ORDER BY at"):
            pt = _time(at)
            if 8 <= pt.hour < 20 and pt <= local:
                days[pt.date()].append(pt)
                if condition == "ok":
                    ok[pt.date()].add((pt.hour, pt.minute // 30))
                elif condition != "waiting":
                    unhealthy[pt.date()] += 1
        complete = []
        daily = {}
        for day, marks in days.items():
            start = marks[0].replace(hour=8, minute=0, second=0, microsecond=0)
            edges = [start, *marks, start.replace(hour=20)]
            gap = max((b - a).total_seconds() for a, b in zip(edges, edges[1:], strict=False))
            daily[str(day)] = dict(
                samples=len(marks), max_gap_seconds=gap, healthy_slots=len(ok[day]), unhealthy=unhealthy[day]
            )
            if gap <= 60 and day <= through:
                online.append(str(day))
                if len(ok[day]) == 24 and not unhealthy[day]:
                    complete.append(day)
        audits = Counter()
        seconds = [r[0] for r in db.execute("SELECT seconds FROM review_metrics WHERE seconds IS NOT NULL")]
        for _, audit in db.execute("""SELECT seconds,audit FROM review_metrics m
            JOIN reviews r USING(seq) WHERE audit IS NULL OR NOT EXISTS(
                SELECT 1 FROM reviews r2 JOIN review_metrics m2 USING(seq)
                WHERE r2.post=r.post AND r2.version=r.version AND m2.audit IS NOT NULL AND r2.seq>r.seq)"""):
            if audit:
                audits[audit] += 1

        hours = Counter()
        latency = []
        accepted = []
        checks = Counter()
        for (
            observed,
            created,
            finished,
        ) in db.execute("""SELECT e.observed,q.created,a.finished FROM outbox q
            JOIN events e USING(run,post,kind)
            LEFT JOIN message_members m USING(run,post,kind,version)
            LEFT JOIN attempts a ON (a.channel,a.recipient,a.batch)=(m.channel,m.recipient,m.batch)
              AND a.status='accepted'
            WHERE e.kind IN ('new','reopened','changed')"""):
            if not observed:
                continue
            checks[_time(observed).strftime("%Y-%m-%d")] += 1
            hours[_time(observed).strftime("%H")] += 1
            elapsed = (datetime.fromisoformat(created) - datetime.fromisoformat(observed)).total_seconds()
            if elapsed >= 0:
                latency.append(elapsed)
            if finished and _time(finished) >= _time(observed):
                accepted.append((_time(finished) - _time(observed)).total_seconds())
        return dict(
            daily=daily,
            events_by_day=checks,
            queue_samples=len(latency),
            complete_days=[str(d) for d in complete],
            online_days=online,
            required_days=[str(day) for day in required],
            shadow_ready=all(day in complete for day in required),
            observed_by_hour_pt=hours,
            observation_to_queue_p95_seconds=p95(latency),
            observation_to_channel_p95_seconds=p95(accepted),
            channel_samples=len(accepted),
            accepted_messages=db.execute("""SELECT count(*) FROM attempts a WHERE status='accepted'
              AND EXISTS(SELECT 1 FROM message_members m WHERE
              (a.channel,a.recipient,a.batch)=(m.channel,m.recipient,m.batch))""").fetchone()[0],
            review_p95_seconds=p95(seconds),
            review_samples=len(seconds),
            audit=audits,
            delivery=dict(db.execute("SELECT status,count(*) FROM attempts GROUP BY status")),
            unverified=["source_commit_latency", "device_read", "independent_recall"],
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--handoff", action="store_true")
    args = parser.parse_args()
    print(json.dumps(handoff(args.state) if args.handoff else report(args.state), indent=2))


if __name__ == "__main__":
    main()
