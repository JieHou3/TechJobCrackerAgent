"""Conservative, read-only evidence screening for current official board postings."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from contextlib import closing
from pathlib import Path
from sqlite3 import Row, connect
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict

from . import discovery_store as ledger
from .config import Settings
from .discovery_service import _source_file
from .domain import InvariantError, Job
from .source_catalog import US_STATES_AND_DC

RULE_VERSION = "phase1-eligibility-v2"
EvidenceState = Literal["met", "unmet", "review"]
US = r"(?:U\.?S\.?(?:A\.?)?|United States(?: of America)?)"
US_LOCATION = re.compile(
    rf"(?<!\w)(?:United States|US|U\.S\.?|U\.?S\.?A\.?)(?!\w)|,\s*(?:{'|'.join(US_STATES_AND_DC)})(?=\b)"
)
OTHER_LOCATION = re.compile(
    r"(?:,|^| - )\s*(?:Canada|United Kingdom|India|Germany|Australia|"
    r"France|Japan|China|Singapore|Brazil|Mexico|Netherlands|Spain|Ireland)\s*$",
    re.I,
)
MULTIPLE_LOCATION = re.compile(r"[;/|]|\s\b(?:and|or)\b\s", re.I)
EARLY = re.compile(
    r"\b(?:new grad(?:uate)?|entry[- ]level|early[- ]career|university graduate|intern(?:ship)?|co[- ]op)\b", re.I
)
MID_SENIOR = re.compile(
    r"^\s*(?:sr\.?|senior|staff|principal|lead|mid[- ]level|intermediate)\b|"
    r"(?:,|\s[-–])\s*(?:senior|mid[- ]level|intermediate|staff|principal)\s*$",
    re.I,
)
SPONSOR_DENIAL = re.compile(
    r"(?:(?:we|this (?:role|position)|the company) "
    r"(?:do(?:es)? not|will not|cannot|can not) (?:offer|provide|support) "
    r"(?:(?:employment|work|visa|immigration) )?sponsorship|"
    r"(?:(?:employment|work|visa|immigration) )?sponsorship (?:is not|will not be) "
    r"(?:available|offered|provided)(?: for this (?:role|position))?)"
    r"(?:[,]? (?:now or in the future|now or at any time in the future))?[.!]?",
    re.I,
)
SPONSOR_VERB_DENIAL = re.compile(
    r"(?:we|the company|this (?:role|position)) (?:cannot|can not|will not|do not|does not|are unable to|is unable to) "
    r"sponsor (?:an? )?(?:employment|work) visas? (?:now or (?:at any time )?in the future)[.!]?",
    re.I,
)
SPONSOR_TOPIC = re.compile(r"\b(?:sponsorship|sponsor(?:s|ing|ed)?|H-?1B)\b", re.I)
QUALIFIER = re.compile(
    r"\b(?:except(?:ion|ions)?|unless|case[- ]by[- ]case|may be considered|may be available|"
    r"offers? sponsorship|sponsorship is available)\b",
    re.I,
)
WORK_AUTH = re.compile(
    rf"(?:(?:applicants|candidates|you) )?(?:must|need to) (?:currently )?"
    rf"be (?:legally )?authorized to work in (?:the )?{US}(?: at (?:the )?time of application)?[.!]?",
    re.I,
)
IDENTITY = re.compile(
    rf"(?:(?:applicants|candidates|you) )?must be (?:a )?"
    rf"(?P<identity>{US} citizens?(?: or (?:lawful )?(?:{US} )?permanent residents?)?"
    rf"|(?:lawful )?(?:{US} )?permanent residents?)[.!]?",
    re.I,
)
SECRET = re.compile(
    r"(?:(?:an? )?(?:active|current) (?:U\.?S\.? )?Secret(?: security)? clearance is required|"
    r"(?:(?:applicants|candidates|you) )?must (?:hold|have) an? (?:active|current) "
    r"(?:U\.?S\.? )?Secret(?: security)? clearance)[.!]?",
    re.I,
)
EXPORT = re.compile(r"\b(?:export control(?:s|led)?|ITAR|EAR compliance|U\.S\. persons?|US persons?)\b", re.I)
IDENTITY_TOPIC = re.compile(r"\b(?:citizenship|(?:U\.?S\.?) citizen|permanent resident|green card)\b", re.I)
CLEARANCE_TOPIC = re.compile(r"\b(?:clearance|cleared at the|cleared to)\b", re.I)
EDUCATION = re.compile(r"\b(?:bachelor|master|ph\.?d\.?|degree|years? of (?:[\w-]+ ){0,5}experience)\b", re.I)
GRADUATION = re.compile(
    r"\b(?:graduat(?:e|ion|ing) (?:between|by|in|after|before)|"
    r"return(?:ing)? to (?:school|university|college)|remain enrolled|enrolled (?:after|following))\b",
    re.I,
)
SENTENCES = re.compile(r"\n+|(?<!\b[A-Z]\.)(?<=[.!?])\s+(?=[A-Z])")


class EligibilityFacts(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    currently_us_work_authorized: bool | None = None
    needs_future_sponsorship: bool | None = None
    us_citizen: bool | None = None
    us_permanent_resident: bool | None = None
    has_active_secret_clearance: bool | None = None
    exclude_mid_and_senior: bool = True
    us_only: bool = True

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


def _requirements(text: str) -> list[str]:
    lines = [part.strip(" \t•-–") for part in SENTENCES.split(text)]
    return [line for line in lines if line]


def _add(evidence: list[dict], field: str, state: EvidenceState, rule: str, quote: str = "") -> None:
    evidence.append({"field": field, "status": state, "rule": rule, "quote": quote[:500]})


def _location(evidence: list[dict], value: str, us_only: bool) -> None:
    if not us_only:
        return
    text = value.strip()
    country = re.search(r"(?<!\w)(?:USA?|U\.S\.(?:A\.)?|United States)(?!\w)", text, re.I)
    foreign = OTHER_LOCATION.search(text)
    explicit_state = re.search(r",\s*([A-Z]{2})$", text)
    if country and not foreign:
        _add(evidence, "location", "met", "us_country_signal", value)
    elif foreign and not country and not MULTIPLE_LOCATION.search(text):
        _add(evidence, "location", "unmet", "explicit_non_us_location", value)
    elif (
        explicit_state
        and US_LOCATION.search(text)
        and not MULTIPLE_LOCATION.search(text)
        and explicit_state[1] in US_STATES_AND_DC
        and explicit_state[1] != "CA"
        and not text.casefold().startswith("remote")
    ):
        _add(evidence, "location", "met", "us_location_signal", value)
    else:
        _add(evidence, "location", "review", "us_location_unconfirmed", value)


def _fact(value: bool | None) -> EvidenceState:
    return {True: "met", False: "unmet", None: "review"}[value]


def _identity_status(facts: EligibilityFacts, identity: str) -> EvidenceState:
    residents = "permanent resident" in identity.casefold()
    citizens = "citizen" in identity.casefold()
    if residents and citizens:
        checks = (facts.us_citizen, facts.us_permanent_resident)
        return "met" if True in checks else "review" if None in checks else "unmet"
    return _fact(facts.us_citizen if citizens else facts.us_permanent_resident)


def _sponsorship(evidence: list[dict], lines: list[str], facts: EligibilityFacts) -> None:
    mentions = [line for line in lines if SPONSOR_TOPIC.search(line)]
    if not mentions and facts.needs_future_sponsorship is True:
        _add(evidence, "future_sponsorship", "review", "sponsorship_unspecified")
    if not mentions or facts.needs_future_sponsorship is False:
        return
    hard = next(
        (line for line in mentions if SPONSOR_DENIAL.fullmatch(line) or SPONSOR_VERB_DENIAL.fullmatch(line)), None
    )
    if (
        hard
        and len(mentions) == 1
        and facts.needs_future_sponsorship is True
        and not any(QUALIFIER.search(line) for line in lines)
    ):
        _add(evidence, "future_sponsorship", "unmet", "explicit_no_sponsorship", hard)
    else:
        _add(evidence, "future_sponsorship", "review", "confirm_future_sponsorship", hard or mentions[0])


def _conditions(evidence: list[dict], lines: list[str], facts: EligibilityFacts) -> None:
    found: set[str] = set()
    exception = any(
        QUALIFIER.search(line) or re.search(r"\balso (?:eligible|accepted|apply)\b", line, re.I) for line in lines
    )
    for line in lines:
        if WORK_AUTH.fullmatch(line):
            state = _fact(facts.currently_us_work_authorized)
            explicit_now = "currently" in line.casefold() or "time of application" in line.casefold()
            if state == "unmet" and not explicit_now:
                state = "review"
            _add(evidence, "current_us_work_authorization", state, "work_authorization_requirement", line)
            found.add("work")
        elif match := IDENTITY.fullmatch(line):
            _add(
                evidence,
                "citizenship_or_residency",
                "review" if exception else _identity_status(facts, match["identity"]),
                "explicit_identity",
                line,
            )
            found.add("identity")
        elif SECRET.fullmatch(line):
            _add(
                evidence,
                "secret_clearance",
                "review" if exception else _fact(facts.has_active_secret_clearance),
                "active_secret_required",
                line,
            )
            found.add("clearance")
    review_topics = (
        ("identity", "citizenship_or_residency", IDENTITY_TOPIC),
        ("clearance", "clearance_evidence", CLEARANCE_TOPIC),
        ("export", "export_controls", EXPORT),
        ("education", "education_experience", EDUCATION),
        ("graduation", "graduation_and_return", GRADUATION),
    )
    for checked, field, pattern in review_topics:
        if checked not in found and (quote := next((line for line in lines if pattern.search(line)), None)):
            _add(evidence, field, "review", "unresolved_requirement", quote)


def assess(job: Job, facts: EligibilityFacts, *, detail_current: bool = True) -> dict:
    evidence: list[dict] = []
    if not detail_current:
        _add(evidence, "job_description", "review", "current_details_pending")
        return {
            "status": "needs_review",
            "evidence": evidence,
            "rules_version": RULE_VERSION,
            "facts_fingerprint": facts.fingerprint,
        }
    early, senior = EARLY.search(job.title), MID_SENIOR.search(job.title)
    if senior and facts.exclude_mid_and_senior and not early:
        _add(evidence, "level", "unmet", "explicit_mid_or_senior_title", job.title)
    elif early and not senior:
        _add(evidence, "level", "met", "explicit_early_career_title", job.title)
    elif facts.exclude_mid_and_senior:
        _add(evidence, "level", "review", "level_unconfirmed", job.title)
    _location(evidence, job.location, facts.us_only)
    if job.description.strip():
        lines = _requirements(job.description)
        _conditions(evidence, lines, facts)
        _sponsorship(evidence, lines, facts)
    else:
        _add(evidence, "job_description", "review", "current_details_pending")
    signals = {item["status"] for item in evidence}
    status = "excluded" if "unmet" in signals else "needs_review" if "review" in signals else "potentially_eligible"
    return {
        "status": status,
        "evidence": evidence,
        "rules_version": RULE_VERSION,
        "facts_fingerprint": facts.fingerprint,
    }


def read_eligibility(settings: Settings, facts_file: str | None, limit: int) -> dict:
    if not 1 <= limit <= 1000:
        raise InvariantError("Eligibility limit must be from 1 to 1000")
    settings.validate_storage_boundary()
    facts = EligibilityFacts()
    if facts_file:
        path = _source_file(Path(settings.storage.data_dir), facts_file)
        if path.suffix.lower() not in {".yaml", ".yml"} or path.stat().st_size > 8192:
            raise InvariantError("Expected a local YAML eligibility-facts file of at most 8 KiB")
        facts = EligibilityFacts.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    result = {"results": [], "counts": {}, "rules_version": RULE_VERSION, "facts_fingerprint": facts.fingerprint}
    db_path = Path(settings.storage.db_path).resolve()
    if not db_path.exists():
        return result
    with closing(connect(f"{db_path.as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = Row
        db.execute("BEGIN")
        if not ledger.installed(db):
            return result
        rows = db.execute(
            """WITH current AS (
                SELECT o.*, row_number() OVER (PARTITION BY o.post_id
                    ORDER BY o.last_seen_run DESC, o.detail_pending, o.scope, o.post_id) AS rank
                FROM job_observations o
            )
            SELECT o.job_id,o.post_id,o.url,o.scope,o.detail_pending,o.version_hash,o.first_seen_at,
                   count(*) OVER (PARTITION BY o.job_id) AS paths,
                   CASE WHEN o.detail_pending=0 THEN v.data END AS current_data,
                   j.data AS fallback_data
            FROM current o JOIN jobs j ON j.id=o.job_id
            LEFT JOIN job_versions v USING (scope,post_id,version_hash)
            WHERE o.rank=1 AND o.state='active' ORDER BY o.first_seen_at DESC,o.post_id LIMIT ?""",
            (limit,),
        )
        for row in rows:
            data = row["current_data"]
            job = Job.model_validate_json(data or row["fallback_data"])
            evidence = assess(job, facts, detail_current=bool(data))
            result["results"].append(
                {
                    "job_id": row["job_id"],
                    "post_id": row["post_id"],
                    "location": job.location if data else None,
                    "identity_review": row["paths"] > 1,
                    "source": row["scope"],
                    "url": row["url"],
                    "company": job.company,
                    "title": job.title,
                    "job_version": row["version_hash"] if data else None,
                    "first_seen_at": row["first_seen_at"],
                }
                | evidence
            )
    result["counts"] = dict(Counter(job["status"] for job in result["results"]))
    return result
