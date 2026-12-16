"""Deterministic evidence. No inferred candidate facts or guessed posting dates."""

import json
import re
from datetime import datetime, timedelta

import yaml

from .discovery_eligibility import EARLY, MID_SENIOR, RULE_VERSION, EligibilityFacts, assess
from .discovery_matrix import _terms
from .domain import Job
from .pretag import _US_STATES
from .source_catalog import ROLE_TITLES, US_STATES_AND_DC

RULES = RULE_VERSION + "-inbox-3"
FAMILIES = {
    key: _terms(terms + (("ML Engineer", "MLE", "Forward Deployed") if key == "ai" else ()))
    for key, terms in ROLE_TITLES.items()
}
DEGREE = re.compile(r"\b(master(?:[’']?s)?|ph\.?\s?d|doctoral|bachelor(?:[’']?s)?|M\.?S\.?)\b", re.I)
SENIOR = re.compile(r"\b(senior|sr\.?|mid[- ]level|intermediate|principal|staff engineer)\b", re.I)


def recent(original: str | None, now: datetime):
    if not original:
        return False
    try:
        at = datetime.fromisoformat(original)
        return at.tzinfo is not None and timedelta(0) <= now - at <= timedelta(hours=5)
    except ValueError:
        return False


REGION = re.compile(r",\s*(?:" + "|".join(US_STATES_AND_DC) + r"|D\.C\.)(?:\W|$)")
STATE = re.compile(r"\b(?:" + "|".join(re.escape(v) for v in _US_STATES.values() if v != "georgia") + r")\b", re.I)


def screen(job, facts):
    result = assess(job, facts)
    evidence = result["evidence"]
    families = [k for k, pattern in FAMILIES.items() if pattern.search(job.title)]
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
    elif not families or not EARLY.search(job.title) or SENIOR.search(job.title) or MID_SENIOR.search(job.title):
        priority = "broad"
    elif (
        facts.us_only
        and not any(e["field"] == "location" and e["status"] == "met" for e in evidence)
        and not REGION.search(job.location)
        and not STATE.search(job.location)
    ):
        priority = "location_review"
    else:
        priority = "review" if any(e["status"] == "review" for e in evidence) else "priority"
    return priority, families, evidence


def refresh(db, state):
    file = state / "eligibility.yaml"
    if file.is_symlink():
        raise ValueError("Invalid evidence configuration")
    facts = EligibilityFacts.model_validate(yaml.safe_load(file.read_text(encoding="utf-8")) if file.exists() else {})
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
