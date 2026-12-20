"""Synthetic roles for the shared discovery and inbox classifier."""

import pytest

from intent_job_agent.domain import Job
from intent_job_agent.workbench_evidence import EligibilityFacts, screen


def check(title, body="", location="Boston, MA"):
    return screen(
        Job(id="demo", title=title, location=location, description=body, tags=[]),
        EligibilityFacts(needs_future_sponsorship=True),
    )


@pytest.mark.parametrize(
    "title,family",
    [
        ("Summer Intern – Data Science", "applied"),
        ("Software Engineer Intern, ML Frameworks", "ai"),
        ("Master's Internship, Applied Science", "applied"),
        ("Machine Learning Research Intern", "ai"),
        ("New Grad – ML Systems", "ai"),
        ("Data Engineering Intern", "data_platform"),
        ("Process Integration Engineer Intern", "industrial"),
    ],
)
def test_title_recall(title, family):
    priority, roles, _ = check(title)
    assert priority == "review" and family in roles


def test_duties_need_a_technical_role_and_a_matching_sentence():
    duties = "You will build and deploy machine learning models for forecasts."
    p, roles, items = check("Software Engineer Intern", duties)
    assert p == "review" and "ai" in roles
    assert any(i["quote"] == duties for i in items)
    assert check("Recruiting Intern", duties)[0] == "broad"
    assert (
        check("Software Engineer Intern", "Build interfaces. Our company sells machine learning models.")[0] == "broad"
    )


def test_eligibility_is_independent():
    assert check("Senior Data Science Engineer")[0] == "excluded"
    assert check("Data Science Intern", "We do not offer visa sponsorship.")[0] == "excluded"
    assert check("Data Science Intern", location="London, UK")[0] not in ("review", "priority")
    assert check("Data Science Intern", location="Toronto, Canada")[0] == "excluded"
    assert check("AI Engineering Intern II")[0] == "broad"
    assert check("ML Systems Intern", "A PhD is required.")[0] == "degree_review"
    assert check("Data Science PhD Intern", "Doctoral students only.")[0] == "degree_review"
    assert check("ML Systems Intern", "MS or PhD students accepted.")[0] == "review"
