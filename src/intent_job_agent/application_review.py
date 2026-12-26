"""Read the public Greenhouse application schema and keep an auditable, job-specific review packet."""

import json
import re
import sqlite3
from collections import Counter
from contextlib import closing, nullcontext
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import httpx

from .discovery import DiscoveryError, _get, stable_job_id
from .domain import InvariantError, Job
from .network_experience import parsed_response
from .store import Store

DISPOSITIONS = {"needs_review", "ready_for_manual_entry", "skip_optional"}


def source(job: Job) -> tuple[str, str]:
    if job.source != "greenhouse" or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}", job.board):
        raise InvariantError("A stored Greenhouse board posting is required")
    url = urlsplit(job.url)
    candidates = [job.attributes.get("greenhouse_post_id", ""), *parse_qs(url.query).get("gh_jid", [])]
    candidates.append(url.path.rstrip("/").rsplit("/", 1)[-1])
    for candidate in candidates:
        if re.fullmatch(r"[0-9]+", candidate) and stable_job_id("greenhouse", f"{job.board}:{candidate}") == job.id:
            return f"https://boards-api.greenhouse.io/v1/boards/{job.board}/jobs/{candidate}", candidate
    raise InvariantError("Cannot verify the Greenhouse posting ID against the stored job")


@parsed_response
def fetch(job: Job, client: httpx.Client | None, timeout: float) -> dict:
    url, expected = source(job)
    try:
        with nullcontext(client) if client is not None else httpx.Client() as http:
            data = _get(http, url, {"questions": "true"}, timeout)
    except DiscoveryError as error:
        raise InvariantError(str(error)) from error
    if not isinstance(data, dict) or str(data.get("id")) != expected or not isinstance(data.get("questions"), list):
        raise InvariantError("Missing questions or unexpected Greenhouse posting ID")
    if "title" in data and (not isinstance(data["title"], str) or data["title"].split() != job.title.split()):
        raise InvariantError("Changed posting title")
    if "absolute_url" in data:
        live = data["absolute_url"]
        if not isinstance(live, str) or live != job.url:
            raise InvariantError("Changed posting link")
    questions = []
    groups = (
        ("questions", data["questions"]),
        ("location_questions", data.get("location_questions", [])),
        ("compliance", data.get("compliance", [])),
    )
    for group, entries in groups:
        if not isinstance(entries, list):
            raise InvariantError(f"Malformed Greenhouse {group}")
        for i, entry in enumerate(entries, 1):
            if group == "compliance" and isinstance(entry, dict) and "questions" in entry:
                if not isinstance(entry["questions"], list):
                    raise InvariantError("Malformed Greenhouse compliance section")
                for j, question in enumerate(entry["questions"], 1):
                    questions.append(_question(question, f"{group}.{i}.{j}", group))
            else:
                questions.append(_question(entry, f"{group}.{i}", group))
    notices = {key: data[key] for key in _NOTICE_FIELDS if key in data}
    return {
        "job_id": job.id,
        "company": job.company,
        "title": job.title,
        "job_url": job.url,
        "source_url": url + "?questions=true",
        "questions": questions,
        "employer_notices": notices,
    }


def _question(value, key, group):
    if not isinstance(value, dict) or not isinstance(value.get("label"), str) or not value["label"].strip():
        raise InvariantError("Invalid Greenhouse question label")
    fields = value.get("fields")
    if type(value.get("required")) is not bool or not isinstance(fields, list) or not fields:
        raise InvariantError("Invalid Greenhouse question requirements")
    for field in fields:
        if not isinstance(field, dict) or not all(isinstance(field.get(k), str) and field[k] for k in ("name", "type")):
            raise InvariantError("Invalid Greenhouse field")
        if "values" in field and not isinstance(field["values"], list):
            raise InvariantError("Invalid Greenhouse choices")
    return {**value, "key": key, "group": group}


def _row(db, job_id, version=None):
    if version is None:
        return db.execute(
            "SELECT * FROM application_forms WHERE job_id=? ORDER BY version DESC LIMIT 1", (job_id,)
        ).fetchone()
    return db.execute("SELECT * FROM application_forms WHERE job_id=? AND version=?", (job_id, version)).fetchone()


def _packet(db, row):
    events = db.execute(
        "SELECT question_key,revision,disposition,at FROM application_form_reviews "
        "WHERE job_id=? AND version=? ORDER BY rowid",
        (row["job_id"], row["version"]),
    )
    return {
        **json.loads(row["data"]),
        "version": row["version"],
        "saved_at": row["at"],
        "history": [dict(event) for event in events],
    }


def _cache_endpoint(job):
    endpoint, post = source(job)
    url = urlsplit(job.url)
    if (
        not job.title.strip()
        or not job.company.strip()
        or url.scheme != "https"
        or not url.hostname
        or url.username is not None
        or url.port not in (None, 443)
        or re.search(r"[\s\\\x00-\x1f]", job.url)
    ):
        raise InvariantError("Missing posting metadata")
    ids = parse_qs(url.query, keep_blank_values=True).get("gh_jid", [])
    if "greenhouse_post_id" in job.attributes:
        ids.append(job.attributes["greenhouse_post_id"])
    if url.hostname.rstrip(".") in {"boards.greenhouse.io", "job-boards.greenhouse.io", "job-boards.eu.greenhouse.io"}:
        match = re.fullmatch(r"/([^/]+)/jobs/([0-9]+)/?", url.path)
        if not match or match[1] != job.board:
            raise InvariantError("Unmatched board")
        ids.append(match[2])
    if any(candidate != post for candidate in ids):
        raise InvariantError("Conflicting posting identifiers")
    return endpoint


def cached_summary(path, job: Job) -> dict:
    """Read one local snapshot without opening a writable Store or refreshing the form."""
    endpoint = _cache_endpoint(job)
    if path.drive.startswith("\\\\") or path.is_symlink() or not path.is_file():
        raise InvariantError("Missing local cache")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        return form_summary(db, job, endpoint)


def form_summary(db, job, endpoint):
    row = _row(db, job.id)
    if row is None:
        raise InvariantError("No local form")
    try:
        summary = _summary(_packet(db, row), job, endpoint)
        json.dumps(summary, ensure_ascii=False, allow_nan=False).encode()
        return summary
    except (KeyError, IndexError, TypeError, AttributeError, RecursionError) as exc:
        raise InvariantError("Invalid local form") from exc


# Only the public display fields belong in a browser response. The full provider
# packet, including nested compliance metadata, stays in the local agent cache.
_NOTICE_FIELDS = {
    "data_compliance",
    "demographic_questions",
    "ai_disclaimer",
    "include_ai_disclaimer",
    "ai_opt_out_request_url",
    "compliance",
}
_DETAIL_FIELDS = {
    "label",
    "value",
    "type",
    "name",
    "description",
    "required",
    "text",
    "title",
    "questions",
    "answer_options",
    "options",
    "fields",
    "values",
    "requires_consent",
    "requires_retention_consent",
    "requires_processing_consent",
    "retention_period",
    "consent_text",
    "id",
}


def _summary(form, job, endpoint):
    identity = dict(
        job_id=job.id, source_url=endpoint + "?questions=true", job_url=job.url, company=job.company, title=job.title
    )
    if any(form[key] != value for key, value in identity.items()):
        raise InvariantError("Unmatched posting")
    if (
        not isinstance(form["questions"], list)
        or not form["questions"]
        or not isinstance(form["employer_notices"], dict)
        or type(form["version"]) is not int
        or form["version"] < 1
        or datetime.fromisoformat(form["saved_at"]).tzinfo is None
    ):
        raise InvariantError("Incomplete form")

    def display(value, allowed):
        nonlocal omitted
        if isinstance(value, list):
            return [display(v, allowed) for v in value]
        if isinstance(value, dict):
            omitted |= bool(value.keys() - allowed)
            return {k: display(v, allowed) for k, v in value.items() if k in allowed}
        return value

    raw_notices = form["employer_notices"]
    omitted = bool(raw_notices.keys() - _NOTICE_FIELDS)
    notices = {k: display(v, _DETAIL_FIELDS) for k, v in raw_notices.items() if k in _NOTICE_FIELDS}
    questions = {}
    counts = {"questions": 0, "location_questions": 0}
    for item in form["questions"]:
        key, group = item["key"], item["group"]
        if (
            group not in ("questions", "location_questions", "compliance")
            or key in questions
            or not re.fullmatch(group + r"[.][1-9][0-9]*(?:[.][1-9][0-9]*)?", key)
        ):
            raise InvariantError("Invalid question key")
        if group in counts:
            counts[group] += 1
            if key != f"{group}.{counts[group]}":
                raise InvariantError("Missing question")
        question = _question(item, key, group)
        fields = [
            dict(name=field["name"], type=field["type"], values=display(field.get("values", []), {"label", "value"}))
            for field in question["fields"]
        ]
        questions[key] = dict(
            key=key,
            group=group,
            label=question["label"],
            required=question["required"],
            fields=fields,
            disposition="needs_review",
            revision=0,
        )
    for event in form["history"]:
        q = questions[event["question_key"]]
        status = event["disposition"]
        if (
            event["revision"] != q["revision"] + 1
            or status not in DISPOSITIONS
            or (q["required"] and status == "skip_optional")
        ):
            raise InvariantError("Invalid review history")
        q.update(revision=event["revision"], disposition=status)
    pending = sum(q["required"] and q["disposition"] == "needs_review" for q in questions.values())
    hidden = not omitted and _hidden_attributes(form)
    return dict(
        version=form["version"],
        saved_at=form["saved_at"],
        source_url=form["source_url"],
        questions=list(questions.values()),
        notices=notices,
        omitted=omitted or hidden,
        **({"extra_warning": True} if hidden else {}),
        pending_required=pending,
    )


def _comparable(notices):
    sections = notices.get("compliance")
    if not isinstance(sections, list):
        return json.dumps(notices, sort_keys=True, allow_nan=False)

    def section(value):
        if not isinstance(value, dict) or not isinstance(value.get("questions"), list):
            return value
        return dict(value, questions=sorted(value["questions"], key=lambda q: json.dumps(q, sort_keys=True)))

    return json.dumps(dict(notices, compliance=[section(v) for v in sections]), sort_keys=True, allow_nan=False)


def visible_changes(previous, current):
    def entries(summary):
        for q in summary["questions"]:
            item = {field: q[field] for field in ("group", "label", "required", "fields")}
            yield json.dumps(item, sort_keys=True, allow_nan=False)

    before, after = (Counter(entries(view)) for view in (previous, current))
    return dict(
        previous=previous["version"],
        before=[json.loads(k) for k in (before - after).elements()],
        after=[json.loads(k) for k in (after - before).elements()],
        notices_changed=_comparable(previous["notices"]) != _comparable(current["notices"]),
        incomplete=previous["omitted"] or current["omitted"],
    )


def _hidden_attributes(packet):
    for question in packet["questions"]:
        if question.keys() - {"key", "group", "label", "required", "fields"}:
            return True
        if any(field.keys() - {"name", "type", "values"} for field in question["fields"]):
            return True
    return False


def previous_changes(db, job, current):
    if current["version"] == 1:
        return None
    try:
        row = _row(db, job.id, current["version"] - 1)
        if row is None:
            return {"unavailable": True}
        packet = _packet(db, row)
        previous = _summary(packet, job, _cache_endpoint(job))
        json.dumps(previous, ensure_ascii=False, allow_nan=False).encode()
        return visible_changes(previous, current)
    except (
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        RecursionError,
        OverflowError,
        sqlite3.OperationalError,
    ):
        return {"unavailable": True}


def saved(store: Store, job_id: str, version: int | None = None) -> dict:
    with store.exclusive():
        row = _row(store.db, job_id, version)
        if row is None:
            raise InvariantError("No saved application form at the requested version")
        return _packet(store.db, row)


def prepare(store, job, client, timeout, refresh):
    source(job)
    with store.exclusive():
        row = _row(store.db, job.id)
        if row and not refresh:
            return _packet(store.db, row)
        initial = row["version"] if row else 0
    data = json.dumps(fetch(job, client, timeout), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    with store.exclusive():
        row = _row(store.db, job.id)
        if row and row["data"] == data:
            return _packet(store.db, row)
        if (row["version"] if row else 0) != initial:
            raise InvariantError("Another request saved a newer form version; reopen the current packet")
        store.db.execute(
            "INSERT INTO application_forms VALUES(?,?,?,?)", (job.id, initial + 1, datetime.now(UTC).isoformat(), data)
        )
        return _packet(store.db, _row(store.db, job.id))


def revise(store, job_id, version, question_key, disposition, expected_revision):
    if disposition not in DISPOSITIONS:
        raise InvariantError("Unknown review disposition")
    with store.exclusive():
        row = _row(store.db, job_id)
        if not row or row["version"] != version:
            raise InvariantError("Review requires the current form version")
        packet = _packet(store.db, row)
        question = next((q for q in packet["questions"] if q["key"] == question_key), None)
        if question is None:
            raise InvariantError("Unknown question in this form version")
        if disposition == "skip_optional" and question["required"]:
            raise InvariantError("Cannot skip a required question")
        history = [e for e in packet["history"] if e["question_key"] == question_key]
        if len(history) != expected_revision:
            raise InvariantError("Review revision changed; reopen the packet before revising it")
        store.db.execute(
            "INSERT INTO application_form_reviews VALUES(?,?,?,?,?,?)",
            (job_id, version, question_key, expected_revision + 1, disposition, datetime.now(UTC).isoformat()),
        )
        return _packet(store.db, row)
