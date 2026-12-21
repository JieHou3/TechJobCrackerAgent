"""Deterministic evidence. No inferred candidate facts or guessed posting dates."""

import json
import re
from datetime import datetime, timedelta

import yaml

from .discovery_eligibility import EARLY, MID_SENIOR, RULE_VERSION, EligibilityFacts, assess
from .discovery_roles import OTHER, roles
from .domain import Job
from .pretag import _US_STATES
from .source_catalog import US_STATES_AND_DC

RULES = RULE_VERSION + "-inbox-4"
DEGREE = re.compile(r"\b(master(?:[’']?s)?|ph\.?\s?d|doctoral|bachelor(?:[’']?s)?|M\.?S\.?)\b", re.I)
SENIOR = re.compile(r"\b(senior|sr\.?|mid[- ]level|intermediate|principal|staff engineer|II|III|IV)\b", re.I)


def recent(original: str | None, now: datetime):
    if not original:
        return False
    try:
        at = datetime.fromisoformat(original)
        return at.tzinfo is not None and timedelta(0) <= now - at <= timedelta(hours=5)
    except ValueError:
        return False


DOCTORATE = re.compile(r"\b(?:ph\.?\s?d|doctorate|doctoral)\b", re.I)
ALTERNATIVE = re.compile(r"\b(?:master(?:[’']?s)?|bachelor(?:[’']?s)?|[MB]\.?S\.?|undergraduate)\b", re.I)
REGION = re.compile(r",\s*(?:" + "|".join(US_STATES_AND_DC) + r"|D\.C\.)(?:\W|$)")
STATE = re.compile(r"\b(?:" + "|".join(re.escape(v) for v in _US_STATES.values() if v != "georgia") + r")\b", re.I)


def screen(job, facts):
    result = assess(job, facts)
    evidence = result["evidence"]
    matches = roles(job.title, job.description)
    families = list(matches)
    for key, quote in matches.items():
        if quote:
            evidence.append(dict(field="role", status="review", rule="duties_" + key, quote=quote))
    for line in re.split(r"(?<!\bPh\.D\.)(?<!\bM\.S\.)(?<=[.!?])\s+|\n", job.description):
        match = DEGREE.search(line)
        if match and not any(line.strip() in item["quote"] for item in evidence):
            evidence.append(
                dict(
                    field="education_experience",
                    status="review",
                    rule="degree_mention",
                    quote=line[max(0, match.start() - 160) : match.end() + 300].strip(),
                )
            )
    if facts.exclude_mid_and_senior and SENIOR.search(job.title) and not MID_SENIOR.search(job.title):
        evidence.append(dict(field="level", status="review", rule="conflicting_level", quote=job.title))
    if facts.needs_future_sponsorship is None:
        evidence.append(dict(field="future_sponsorship", status="review", rule="facts_unknown", quote=""))
    if result["status"] == "excluded":
        priority = "excluded"
    elif (
        not families
        or OTHER.search(job.title)
        or not EARLY.search(job.title)
        or SENIOR.search(job.title)
        or MID_SENIOR.search(job.title)
    ):
        priority = "broad"
    elif (
        facts.us_only
        and not any(e["field"] == "location" and e["status"] == "met" for e in evidence)
        and not REGION.search(job.location)
        and not STATE.search(job.location)
    ):
        priority = "location_review"
    elif (
        DOCTORATE.search(job.title)
        or any(
            DOCTORATE.search(e["quote"]) and re.search(r"required|must|pursuing|enrolled|only", e["quote"], re.I)
            for e in evidence
            if e["field"] == "education_experience"
        )
    ) and not ALTERNATIVE.search(job.title + " " + job.description):
        priority = "degree_review"
        evidence.append(dict(field="education_experience", status="review", rule="verify_doctorate", quote=job.title))
    else:
        priority = "review" if any(e["status"] == "review" for e in evidence) else "priority"
    return priority, families, evidence


def read_facts(state):
    file = state / "eligibility.yaml"
    if file.is_symlink():
        raise ValueError("Invalid evidence configuration")
    facts = EligibilityFacts.model_validate(yaml.safe_load(file.read_text(encoding="utf-8")) if file.exists() else {})
    return facts


def current_evidence(db, state):
    try:
        fingerprint = RULES + read_facts(state).fingerprint
    except (OSError, ValueError, yaml.YAMLError):
        return False
    return (
        db.execute(
            "SELECT 1 FROM evidence JOIN cards USING(post,version) WHERE fingerprint IS NOT ? LIMIT 1", (fingerprint,)
        ).fetchone()
        is None
    )


def refresh(db, state):
    facts = read_facts(state)
    db.execute("""CREATE TABLE IF NOT EXISTS evidence(post TEXT PRIMARY KEY,version TEXT,
        fingerprint TEXT,priority TEXT,families TEXT,reasons TEXT,items TEXT)""")
    fingerprint = RULES + facts.fingerprint
    count = 0
    for post, version, data in db.execute(
        """SELECT post,version,data FROM cards c WHERE NOT EXISTS(
            SELECT 1 FROM evidence e WHERE e.post=c.post AND e.version=c.version AND e.fingerprint=?)""",
        (fingerprint,),
    ).fetchall():
        raw = json.loads(data)
        raw.setdefault("tags", [])
        priority, families, evidence = screen(Job.model_validate(raw), facts)
        reasons = sorted({e["field"] for e in evidence if e["status"] != "met"})
        db.execute(
            "INSERT OR REPLACE INTO evidence VALUES(?,?,?,?,?,?,?)",
            (post, version, fingerprint, priority, json.dumps(families), json.dumps(reasons), json.dumps(evidence)),
        )
        count += 1
    return count
