"""Private review snapshots and offline paired ranking comparison."""

import json
from contextlib import closing
from pathlib import Path

from .workbench import connect, private
from .workbench_evidence import current_evidence
from .workbench_review import statuses, validate_source


def archive(db, request, seq):
    data, url, items = db.execute(
        """SELECT data,url,items FROM cards JOIN evidence USING(post,version)
        WHERE post=? AND version=?""",
        (request.post, request.version),
    ).fetchone()
    job = json.loads(data)
    body = {key: job.get(key) for key in ("company", "title", "description", "location")}
    body.update(url=url, evidence=json.loads(items), refs=request.refs, version=request.version, post=request.post)
    db.execute("INSERT INTO packets VALUES(?,?)", (seq, json.dumps(body, ensure_ascii=False)))


def packet(state, post, version):
    with closing(private(state)) as db:
        db.execute("BEGIN")
        action = statuses(db).get(post, {})
        if action.get("action") != "prepare" or not current_evidence(db, state):
            return None
        row = db.execute(
            """SELECT body,scope,run FROM packets JOIN reviews USING(seq)
            JOIN cards USING(post,version) JOIN evidence USING(post,version)
            WHERE seq=? AND post=? AND version=? AND evidence.priority!='excluded'""",
            (action["seq"], post, version),
        ).fetchone()
        if not row:
            return None
        origin = Path(db.execute("SELECT value FROM meta WHERE key='origin'").fetchone()[0])
        with closing(connect(origin, True)) as src:
            src.execute("BEGIN")
            try:
                validate_source(src, post, version, row["scope"], row["run"])
            except ValueError:
                return None
        return json.loads(row["body"]) | {"review_seq": action["seq"]}


def application_check(state, payload, digest, secret, cache):
    from .application_review import cached_summary
    from .domain import Job
    from .resume_draft import verified_attachment

    prepared, _ = verified_attachment(state, payload, digest, secret)
    with closing(private(state)) as db:
        row = db.execute(
            "SELECT data,url FROM cards WHERE post=? AND version=?", (prepared["post"], prepared["version"])
        ).fetchone()
    if not row:
        raise ValueError("Missing card")
    job = Job.model_validate_json(row["data"])
    if (
        job.id != prepared["post"]
        or row["url"] != prepared["url"]
        or any(getattr(job, key) != prepared[key] for key in ("url", "company", "title"))
    ):
        raise ValueError("Posting changed")
    summary = cached_summary(cache, job)
    if verified_attachment(state, payload, digest, secret)[0] != prepared:
        raise ValueError("Preparation changed")
    return summary | {"draft": payload["ticket"].split(".")[0]}


def compare(rows, limit=20):
    # Stable sort preserves newest first within each evidence tier.
    a = rows[:limit]
    b = sorted(rows, key=lambda r: r["priority"] != "priority")[:limit]

    def score(group):
        positive = sum(r["audit"] in ("useful", "missed") for r in group)
        unknown = sum(r["audit"] is None for r in group)
        return dict(positive=positive, unknown=unknown, negative=len(group) - positive - unknown)

    def difference(group, other):
        ids = {r["post"] for r in other}
        return [f"{r['company']} · {r['title']} · {r['post']}" for r in group if r["post"] not in ids]

    return dict(total=len(rows), baseline=score(a), candidate=score(b), entered=difference(b, a), left=difference(a, b))


def replay(state):
    with closing(private(state)) as db:
        db.execute("BEGIN")
        if not current_evidence(db, state):
            raise ValueError("Refresh required")
        actions = statuses(db)
        labels = {}
        for post, stamp, audit in db.execute("""SELECT post,stamp,audit FROM reviews JOIN review_metrics USING(seq)
                WHERE audit IS NOT NULL ORDER BY seq"""):
            if actions.get(post, {}).get("stamp") == stamp:
                labels[post] = audit
        rows = db.execute("""SELECT post,priority,json_extract(data,'$.title') title,
                json_extract(data,'$.company') company FROM cards JOIN evidence USING(post,version)
                WHERE priority IN ('priority','review') ORDER BY first_seen DESC,post""")
        return compare([dict(r) | dict(audit=labels.get(r["post"])) for r in rows])
