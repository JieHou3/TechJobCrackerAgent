"""Synthetic eligibility text and immutable source-version acceptance."""

from intent_job_agent.discovery_eligibility import EligibilityFacts, assess, read_eligibility
from intent_job_agent.domain import Job

from . import test_incremental_discovery as samples
from .test_incremental_discovery import posting

feed_fixture = samples.feed


def candidate(**fields):
    return EligibilityFacts.model_validate(fields)


def role(description="Build ML systems.", title="New Grad ML Engineer", location="San Diego, CA"):
    return Job(
        id="synthetic",
        title=title,
        url="https://jobs.example.com/1",
        description=description,
        location=location,
        tags=[],
    )


def states(report):
    return {entry["field"]: entry["status"] for entry in report["evidence"]}


def test_future_work_sponsorship_is_independent_from_current_authorization():
    report = assess(
        role("Must be authorized to work in the United States. We do not offer visa sponsorship now or in the future."),
        candidate(currently_us_work_authorized=True, needs_future_sponsorship=True),
    )
    assert states(report)["current_us_work_authorization"] == "met"
    assert states(report)["future_sponsorship"] == "unmet"
    assert report["status"] == "excluded"
    assert report["evidence"][-1]["quote"]


def test_exception_and_historical_sponsorship_wording_stay_for_review():
    facts = candidate(needs_future_sponsorship=True)
    for text in (
        "We currently do not sponsor visas.",
        "We do not offer visa sponsorship, except for selected candidates.",
        "We do not offer visa sponsorship. Exceptions may be considered for this role.",
    ):
        result = assess(role(text), facts)
        assert result["status"] == "needs_review"
        assert states(result)["future_sponsorship"] == "review"


def test_citizen_or_resident_condition_requires_both_personal_facts_to_exclude():
    job = role("Applicants must be U.S. citizens or permanent residents.")
    assert assess(job, candidate(us_citizen=False))["status"] == "needs_review"
    assert assess(job, candidate(us_citizen=False, us_permanent_resident=True))["status"] == "potentially_eligible"
    assert assess(job, candidate(us_citizen=False, us_permanent_resident=False))["status"] == "excluded"


def test_active_clearance_and_ability_to_obtain_are_separate():
    facts = candidate(has_active_secret_clearance=False)
    active = assess(role("An active Secret clearance is required."), facts)
    later = assess(role("Applicants must be able to obtain a Secret clearance."), facts)
    assert states(active)["secret_clearance"] == "unmet"
    assert states(later)["clearance_evidence"] == "review"


def test_levels_location_and_education_edges_are_conservative():
    assert assess(role(title="Senior Data Scientist"), candidate())["status"] == "excluded"
    assert assess(role(title="Mid-Level Data Scientist"), candidate())["status"] == "excluded"
    assert assess(role(title="Data Engineer II"), candidate())["status"] == "needs_review"
    assert (
        assess(role(title="Software Engineering Intern (Senior Year)"), candidate())["status"] == "potentially_eligible"
    )
    assert assess(role(location="Remote"), candidate())["status"] == "needs_review"
    assert assess(role(location="Remote, CA"), candidate())["status"] == "needs_review"
    assert assess(role(location="Remote - United States"), candidate())["status"] == "potentially_eligible"
    assert assess(role(location="Toronto, Canada"), candidate())["status"] == "excluded"
    report = assess(role("Bachelor's and 2 years of experience, or a Master's degree."), candidate())
    assert report["status"] == "needs_review"
    assert states(report)["education_experience"] == "review"


def test_internship_dates_are_evidence_not_an_inferred_graduation_date():
    report = assess(role("You must return to school after the internship.", title="Data Science Intern"), candidate())
    assert report["status"] == "needs_review"
    assert states(report)["graduation_and_return"] == "review"


def test_source_detail_pending_does_not_use_older_description(feed):
    feed.run(synthetic=[posting(1, title="New Grad Data Scientist", text="<p>We do not offer visa sponsorship.</p>")])
    settings = feed.store.settings
    facts_file = feed.store.path.parent / "eligibility.yaml"
    facts_file.write_text("needs_future_sponsorship: true\n", encoding="utf-8")
    first = read_eligibility(settings, facts_file.name, 20)
    [result] = first["results"]
    assert result["status"] == "excluded"
    assert result["job_version"] and result["facts_fingerprint"]
    assert result["url"] == "https://careers.example/jobs/1"
    feed.run(synthetic=[posting(1, title="New Grad Data Scientist", text="")])
    [pending] = read_eligibility(settings, facts_file.name, 20)["results"]
    assert pending["status"] == "needs_review"
    assert pending["job_version"] is None
    assert "future_sponsorship" not in states(pending)
