"""Read the public Greenhouse application schema and keep an auditable, job-specific review packet."""

import json
import re
from contextlib import nullcontext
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
    notices = {
        key: data[key]
        for key in (
            "data_compliance",
            "demographic_questions",
            "ai_disclaimer",
            "include_ai_disclaimer",
            "ai_opt_out_request_url",
            "compliance",
        )
        if key in data
    }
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


def _row(store, job_id, version=None):
    if version is None:
        return store.db.execute(
            "SELECT * FROM application_forms WHERE job_id=? ORDER BY version DESC LIMIT 1", (job_id,)
        ).fetchone()
    return store.db.execute(
        "SELECT * FROM application_forms WHERE job_id=? AND version=?", (job_id, version)
    ).fetchone()


def _packet(store, row):
    events = store.db.execute(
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


def saved(store: Store, job_id: str, version: int | None = None) -> dict:
    with store.exclusive():
        row = _row(store, job_id, version)
        if row is None:
            raise InvariantError("No saved application form at the requested version")
        return _packet(store, row)


def prepare(store, job, client, timeout, refresh):
    source(job)
    with store.exclusive():
        row = _row(store, job.id)
        if row and not refresh:
            return _packet(store, row)
        initial = row["version"] if row else 0
    data = json.dumps(fetch(job, client, timeout), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    with store.exclusive():
        row = _row(store, job.id)
        if row and row["data"] == data:
            return _packet(store, row)
        if (row["version"] if row else 0) != initial:
            raise InvariantError("Another request saved a newer form version; reopen the current packet")
        store.db.execute(
            "INSERT INTO application_forms VALUES(?,?,?,?)", (job.id, initial + 1, datetime.now(UTC).isoformat(), data)
        )
        return _packet(store, _row(store, job.id))


def revise(store, job_id, version, question_key, disposition, expected_revision):
    if disposition not in DISPOSITIONS:
        raise InvariantError("Unknown review disposition")
    with store.exclusive():
        row = _row(store, job_id)
        if not row or row["version"] != version:
            raise InvariantError("Review requires the current form version")
        packet = _packet(store, row)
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
        return _packet(store, row)
