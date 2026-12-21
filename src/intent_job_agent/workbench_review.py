"""Append-only review history in the private workbench only."""

import hashlib
import json
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .workbench import connect, private


class Review(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    post: str
    version: str
    stamp: str
    expected: int = Field(ge=0)
    action: Literal["pending", "read", "check", "prepare", "referral", "later", "done"]
    seconds: int | None = Field(default=None, ge=0, le=86400)
    audit: Literal["useful", "false_positive", "missed", "correct_skip"] | None = None
    note: str = Field(max_length=1000)
    refs: list[str] = Field(max_length=30)
    priority: Literal["normal", "high"]


def token(version, fingerprint, generation):
    return hashlib.sha256(json.dumps([version, fingerprint, generation]).encode()).hexdigest()


def statuses(db):
    current = {
        post: dict(stamp=token(version, fingerprint, run), seq=0, action="pending")
        for post, version, fingerprint, run in db.execute("""SELECT post,version,fingerprint,
        coalesce((SELECT max(run) FROM events WHERE post=c.post AND kind IN ('changed','reopened')),0)
        FROM cards c JOIN evidence USING(post,version)""")
    }
    for row in db.execute("SELECT * FROM reviews ORDER BY seq"):
        if card := current.get(row["post"]):
            card.update(seq=row["seq"], action=row["action"] if card["stamp"] == row["stamp"] else "pending")
    return current


def history(db, post):
    return [
        dict(r) | {"refs": json.loads(r["refs"])}
        for r in db.execute("SELECT * FROM reviews WHERE post=? ORDER BY seq", (post,))
    ]


def validate_source(src, post, version, scope, run):
    latest = src.execute(
        """SELECT scope,version_hash,state,detail_pending FROM job_observations WHERE post_id=?
            ORDER BY last_seen_run DESC,detail_pending,scope LIMIT 1""",
        (post,),
    ).fetchone()
    if (
        not latest
        or tuple(latest) != (scope, version, "active", 0)
        or src.execute(
            "SELECT 1 FROM discovery_events WHERE post_id=? AND run_id>? AND kind IN ('changed','reopened','closed')",
            (post, run),
        ).fetchone()
    ):
        raise ValueError("Observation no longer current")


def save(state, payload):
    import re

    from .workbench_evidence import current_evidence

    request = Review.model_validate(payload)
    if not all(re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", ref) for ref in request.refs):
        raise ValueError("Only reference identifiers allowed")
    with closing(private(state, False)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            """SELECT scope,run,priority FROM cards JOIN evidence USING(post,version)
                        WHERE post=? AND version=?""",
            (request.post, request.version),
        ).fetchone()
        if not row or (row["priority"] == "excluded" and request.action in ("prepare", "referral")):
            raise ValueError("Not available")
        current = statuses(db)[request.post]
        if current["seq"] != request.expected or current["stamp"] != request.stamp:
            raise ValueError("Refresh this card")
        source = Path(db.execute("SELECT value FROM meta WHERE key='origin'").fetchone()[0])
        with closing(connect(source, True)) as src:
            src.execute("BEGIN")
            validate_source(src, request.post, request.version, row["scope"], row["run"])
            if not current_evidence(db, state):
                raise ValueError("Eligibility changed, refresh required")
            cursor = db.execute(
                """INSERT INTO reviews(post,version,stamp,at,previous,action,priority,note,refs)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    request.post,
                    request.version,
                    request.stamp,
                    datetime.now(UTC).isoformat(),
                    current["action"],
                    request.action,
                    request.priority,
                    request.note,
                    json.dumps(request.refs),
                ),
            )
            db.execute("INSERT INTO review_metrics VALUES(?,?,?)", (cursor.lastrowid, request.seconds, request.audit))
            if request.action == "prepare":
                from .workbench_prep import archive

                archive(db, request, cursor.lastrowid)
            db.commit()
            return dict(seq=cursor.lastrowid, action=request.action)
