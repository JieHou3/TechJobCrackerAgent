"""Private review snapshots and offline paired ranking comparison."""

import hashlib
import json
from contextlib import closing
from datetime import UTC, datetime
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


def _prepared_job(state, payload, digest, secret):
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
    return prepared, job


def fetch_questions(state, payload, digest, secret, timeout):
    from . import application_review as ar
    from .config import validate_legacy_paths
    from .network_experience import guarded_fetch
    from .store import FORM_SCHEMA

    validate_legacy_paths(state)
    prepared, job = _prepared_job(state, payload, digest, secret)
    endpoint = ar._cache_endpoint(job)

    class Reader:
        data_dir = state

        @guarded_fetch
        def fetch(self):
            return ar.fetch(job, None, timeout)

    def version(db):
        return db.execute(
            "SELECT version,data FROM application_forms WHERE job_id=? ORDER BY version DESC LIMIT 1", (job.id,)
        ).fetchone()

    with closing(private(state, False)) as db, db:
        db.executescript(FORM_SCHEMA)
        initial = version(db)
        form = Reader().fetch()
        now = datetime.now(UTC).isoformat()
        ar._summary(dict(form, version=1, saved_at=now, history=[]), job, endpoint)
        data = json.dumps(form, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        db.execute("BEGIN IMMEDIATE")
        if version(db) != initial or _prepared_job(state, payload, digest, secret) != (prepared, job):
            raise ValueError("Review changed")
        if not initial or initial["data"] != data:
            db.execute(
                "INSERT INTO application_forms VALUES(?,?,?,?)",
                (job.id, initial["version"] + 1 if initial else 1, now, data),
            )
        summary = ar.form_summary(db, job, endpoint)
        view = _snapshot(prepared, payload, summary)
        view["changes"] = ar.previous_changes(db, job, summary)
        _followups(db, view)
        _decisions(db, view)
        if _prepared_job(state, payload, digest, secret) != (prepared, job):
            raise ValueError("Review changed")
        return view


def _joint_check(state, payload, digest, secret, cache, *, recheck=False):
    from .application_review import cached_summary, previous_changes
    from .resume_draft import verified_attachment

    prepared, job = _prepared_job(state, payload, digest, secret)
    summary = cached_summary(cache, job)
    if verified_attachment(state, payload, digest, secret)[0] != prepared:
        raise ValueError("Preparation changed")
    if recheck and cached_summary(cache, job) != summary:
        raise ValueError("Form changed during verification")
    view = _snapshot(prepared, payload, summary)
    if cache == state / "workbench.sqlite":
        with closing(private(state)) as db:
            db.execute("BEGIN")
            view["changes"] = previous_changes(db, job, summary)
    return view


def _snapshot(prepared, payload, summary):
    # P5h display-only warnings must not reset existing decisions on the same form.
    identity = summary.copy()
    if identity.pop("extra_warning", False):
        identity["omitted"] = False
    scope = [prepared["post"], prepared["version"], identity]
    stamp = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
    return summary | {"draft": payload["ticket"].split(".")[0], "snapshot": stamp}


def application_check(state, payload, digest, secret, cache, *, edit=False, decision=False):
    keys = {"post", "version", "ticket"}
    if decision:
        if edit or cache != state / "workbench.sqlite":
            raise ValueError("Expected isolated form")
        edit = True
    if edit:
        field = "disposition" if decision else "flag"
        if not isinstance(payload, dict) or set(payload) != keys | {"snapshot", "question", "expected", field}:
            raise ValueError("Invalid fields")
        if type(payload["expected"]) is not int or type(payload[field]) is not (str if decision else bool):
            raise ValueError("Invalid revision or flag")
        attachment = {k: payload[k] for k in keys}
    else:
        attachment = payload
    view = _joint_check(state, attachment, digest, secret, cache)
    stamp = view["snapshot"]
    with closing(private(state, readonly=not edit)) as db, db:
        db.execute("BEGIN IMMEDIATE" if edit else "BEGIN")
        if (
            not edit
            and not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='question_flags'").fetchone()
        ):
            for q in view["questions"]:
                q["follow_up"] = []
            return view
        history = _followups(db, view)
        if cache == state / "workbench.sqlite":
            _decisions(db, view)
        if edit:
            key = payload["question"]
            if payload["snapshot"] != stamp or not isinstance(key, str) or key not in history:
                raise ValueError("Unknown question or changed form")
            if _joint_check(state, attachment, digest, secret, cache, recheck=True)["snapshot"] != stamp:
                raise ValueError("Changed review")
            if decision:
                _record_decision(db, view, payload)
                return view
            events = history[key]
            if payload["expected"] != len(events) or payload["flag"] == bool(events and events[-1]["flag"]):
                raise ValueError("Refresh flags")
            now = datetime.now(UTC).isoformat()
            db.execute(
                "INSERT INTO question_flags VALUES(?,?,?,?,?)", (stamp, key, len(events) + 1, int(payload["flag"]), now)
            )
            events.append(dict(at=now, flag=payload["flag"]))
    return view


def _decisions(db, view):
    from .application_review import DISPOSITIONS

    questions = {q["key"]: q for q in view["questions"]}
    for q in questions.values():
        q["decisions"] = []
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='question_decisions'").fetchone():
        for row in db.execute(
            "SELECT * FROM question_decisions WHERE snapshot=? ORDER BY question,revision", (view["snapshot"],)
        ):
            q = questions.get(row["question"])
            status = row["disposition"]
            if (
                not q
                or row["revision"] != len(q["decisions"]) + 1
                or status not in DISPOSITIONS
                or status == q["disposition"]
                or (status == "skip_optional" and q["required"])
            ):
                raise ValueError("Invalid local review history")
            q["disposition"] = status
            q["decisions"].append(dict(at=row["at"], disposition=status))
    view["pending_required"] = sum(q["required"] and q["disposition"] == "needs_review" for q in questions.values())


def _record_decision(db, view, payload):
    from .application_review import DISPOSITIONS

    q = next(q for q in view["questions"] if q["key"] == payload["question"])
    status = payload["disposition"]
    revision = len(q["decisions"])
    if (
        status not in DISPOSITIONS
        or status == q["disposition"]
        or payload["expected"] != revision
        or (q["required"] and status == "skip_optional")
    ):
        raise ValueError("Invalid or stale review")
    now = datetime.now(UTC).isoformat()
    db.execute(
        "INSERT INTO question_decisions VALUES(?,?,?,?,?)", (view["snapshot"], q["key"], revision + 1, status, now)
    )
    view["pending_required"] += int(q["required"]) * ((status == "needs_review") - (q["disposition"] == "needs_review"))
    q["disposition"] = status
    q["decisions"].append(dict(at=now, disposition=status))


def _followups(db, view):
    history = {q["key"]: [] for q in view["questions"]}
    stamp = view["snapshot"]
    for event in db.execute(
        "SELECT question,revision,flag,at FROM question_flags WHERE snapshot=? ORDER BY question,revision", (stamp,)
    ):
        history[event["question"]].append(dict(at=event["at"], flag=bool(event["flag"])))
    for q in view["questions"]:
        q["follow_up"] = history[q["key"]]
    return history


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
