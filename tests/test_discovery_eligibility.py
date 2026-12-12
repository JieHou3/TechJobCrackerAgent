"""Synthetic eligibility text and immutable source-version acceptance."""

from intent_job_agent.discovery_eligibility import EligibilityFacts, assess, read_eligibility
from intent_job_agent.domain import Job

from . import test_incremental_discovery as samples
from .test_incremental_discovery import posting

feed_fixture = samples.feed


def candidate(**fields):
    return EligibilityFacts.model_validate(fields)


def role(description="Build ML systems.", title="New Grad ML Engineer", location="San Diego, CA, USA"):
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


def test_country_context_beats_state_codes_and_preserves_multiple_paths():
    for location in ("Bengaluru, IN, India", "Mumbai, IN, India", "London, ON, Canada", "Paris, France"):
        assert assess(role(location=location), candidate())["status"] == "excluded"
    for location in (
        "Toronto, CA",
        "Remote, CA",
        "Vancouver, BC, Canada / Seattle, WA",
        "Toronto, Canada; Seattle, WA",
    ):
        assert assess(role(location=location), candidate())["status"] != "excluded"
    assert assess(role(location="Toronto, CA"), candidate())["status"] == "needs_review"
    assert assess(role(location="Indianapolis, IN, USA"), candidate())["status"] == "potentially_eligible"
    assert assess(role(location="Seattle, WA; Toronto, Canada"), candidate())["status"] != "excluded"


def test_verb_sponsorship_has_evidence_even_for_uncertain_scope():
    facts = candidate(needs_future_sponsorship=True, currently_us_work_authorized=True)
    for text in (
        "We cannot sponsor H-1B visas for this role.",
        "We are unable to sponsor or transfer H-1B visas.",
        "We cannot sponsor an employment visa now or in the future. Exceptions apply.",
        "We cannot sponsor an employment visa now or in the future. Sponsorship may be available for graduates.",
    ):
        result = assess(role(text), facts)
        assert states(result)["future_sponsorship"] == "review"
    text = "We cannot sponsor an employment visa now or in the future."
    result = assess(role(text), facts)
    assert states(result)["future_sponsorship"] == "unmet"
    assert result["evidence"][-1]["quote"] == text


def test_exceptions_level_and_experience_do_not_assume_user_facts():
    result = assess(role("Must be a US citizen. Permanent residents are also eligible."), candidate(us_citizen=False))
    assert result["status"] == "needs_review"
    assert assess(role("At least 5 years of hands-on ML experience required."), candidate())["status"] == "needs_review"
    assert assess(role("Reports to a Senior Engineer."), candidate())["status"] == "potentially_eligible"
    assert assess(role(title="Machine Learning Engineer, Senior"), candidate())["status"] == "excluded"
    assert (
        assess(role(title="Software Engineering Intern (Senior Year)"), candidate())["status"] == "potentially_eligible"
    )


def test_unqualified_ca_is_not_proof_of_country():
    assert assess(role(location="San Diego, CA"), candidate())["status"] == "needs_review"


def test_unstated_sponsorship_stays_unknown():
    assert states(assess(role(), candidate(needs_future_sponsorship=True)))["future_sponsorship"] == "review"


def test_frozen_pages_survive_changes_and_exhaust_2501_jobs(feed):
    rows = [posting(i, title=f"Intern {i}") for i in range(2501)]
    feed.run(synthetic=rows)
    config = feed.store.settings
    first = read_eligibility(config, None, 1000)
    assert first["total"] == 2501
    rows[0] = posting(0, title="Changed")
    feed.run(synthetic=[posting(3000, title="Inserted"), *rows])
    second = read_eligibility(config, None, 1000, cursor=first["next_cursor"])
    last = read_eligibility(config, None, 1000, cursor=second["next_cursor"])
    assert [len(page["results"]) for page in (first, second, last)] == [1000, 1000, 501]
    assert last["next_cursor"] is None
    all_rows = [r for page in (first, second, last) for r in page["results"]]
    assert len({r["post_id"] for r in all_rows}) == 2501
    assert {r["title"] for r in all_rows} == {f"Intern {i}" for i in range(2501)}
    assert read_eligibility(config, None, 1)["results"][0]["title"] == "Inserted"


def test_reject_foreign_expired_or_invalid_cursor(feed, monkeypatch):
    import pytest

    from intent_job_agent import discovery_eligibility as module
    from intent_job_agent.domain import InvariantError

    feed.run(synthetic=[posting(1), posting(2)])
    config = feed.store.settings
    cursor = read_eligibility(config, None, 1)["next_cursor"]
    (feed.store.path.parent / "facts.yaml").write_text("needs_future_sponsorship: true")
    for bad, facts in [(cursor, "facts.yaml"), ("../x", None)]:
        with pytest.raises(InvariantError):
            read_eligibility(config, facts, 1, cursor=bad)
    monkeypatch.setattr(module.time, "time", lambda: 10**11)
    with pytest.raises(InvariantError):
        read_eligibility(config, None, 1, cursor=cursor)
