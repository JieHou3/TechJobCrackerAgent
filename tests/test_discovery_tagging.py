"""Synthetic queue tests through the existing MCP tagging entry points."""

import pytest

from intent_job_agent.domain import IntentModel, InvariantError, Vocabulary
from intent_job_agent.tools import Toolbox

from . import test_incremental_discovery as samples
from .conftest import BASE_INTENT, BASE_VOCAB
from .test_incremental_discovery import posting

feed_fixture = samples.feed
TAGS = ["role.ml_engineering"]


def toolbox(feed):
    feed.store.initialize(IntentModel.build(BASE_INTENT), Vocabulary.build(BASE_VOCAB))
    return Toolbox(feed.store.settings, feed.store, feed.store.path.parent, feed.client)


def test_versioned_tagging_updates_unshown_current_canonical_job_without_duplicate_work(feed):
    box = toolbox(feed)
    feed.run(synthetic=[posting(100, title="Machine Learning Engineer", text="<p>Train models.</p>")])
    [first] = box.list_untagged_jobs(brief=True)["jobs"]
    job_id = first["job_id"]
    old_version = box.show_job(job_id, for_tagging=True)["analysis_version"]
    result = box.submit_job_tags(job_id, TAGS, analysis_version=old_version)
    assert result["analysis_version"] == old_version
    assert box.submit_job_tags(job_id, TAGS, analysis_version=old_version)["already_tagged"]
    assert box.get_fetch_status()["tagged_today"] == 1

    feed.run(synthetic=[posting(100, title="Machine Learning Engineer", text="<p>Serve new models in production.</p>")])
    assert feed.store.job(job_id).description == "Train models."
    [changed] = box.list_untagged_jobs(brief=True)["jobs"]
    assert changed["job_id"] == job_id
    current = box.show_job(job_id, for_tagging=True)
    assert current["analysis_version"] != old_version
    assert "Serve new models in production." in current["description"]
    with pytest.raises(InvariantError, match="changed"):
        box.submit_job_tags(job_id, TAGS, analysis_version=old_version)
    assert "Train models." in feed.store.job(job_id).description
    box.submit_job_tags(job_id, TAGS, analysis_version=current["analysis_version"])
    assert "Serve new models" in feed.store.job(job_id).description
    assert box.get_fetch_status()["tagged_today"] == 2
    assert box.list_untagged_jobs(brief=True)["jobs"] == []


def test_seen_job_retains_historical_tags_and_exposes_review_requirement(feed):
    box = toolbox(feed)
    feed.run(synthetic=[posting(100, text="<p>Initial data science work.</p>")])
    job = box.list_untagged_jobs(brief=True)["jobs"][0]
    version = box.show_job(job["job_id"], for_tagging=True)["analysis_version"]
    box.submit_job_tags(job["job_id"], TAGS, analysis_version=version)
    feed.store.save_selection("2026-01-05", [(job["job_id"], "recommended")])
    feed.run(synthetic=[posting(100, text="<p>New data science work.</p>")])
    assert feed.store.job(job["job_id"]).tags == TAGS
    assert box.list_untagged_jobs(brief=True)["jobs"] == []
    assert box.get_fetch_status()["incremental"]["historical_review"] == 1
    with pytest.raises(InvariantError, match="shown"):
        box.submit_job_tags(job["job_id"], TAGS)


def test_unchanged_snapshot_and_pending_details_do_not_require_model_work(feed):
    box = toolbox(feed)
    payload = posting(100, text="<p>Train models.</p>")
    feed.run(synthetic=[payload, posting(200, text="")])
    [job] = box.list_untagged_jobs(brief=True)["jobs"]
    version = box.show_job(job["job_id"], for_tagging=True)["analysis_version"]
    box.submit_job_tags(job["job_id"], TAGS, analysis_version=version)
    feed.run(synthetic=[payload, posting(200, text="")])
    assert box.list_untagged_jobs(brief=True)["jobs"] == []
    assert box.get_fetch_status()["tagged_today"] == 1


def test_submit_checks_the_budget_even_if_another_worker_uses_it_after_listing(feed):
    original = feed.store.settings
    feed.store.settings = original.model_copy(
        update={"tagging": original.tagging.model_copy(update={"daily_budget": 1})}
    )
    box = toolbox(feed)
    feed.run(synthetic=[posting(100, text="<p>Train models.</p>"), posting(200, text="<p>Serve models.</p>")])
    entries = sorted((job.id, box.show_job(job.id, for_tagging=True)["analysis_version"]) for job in feed.store.jobs())
    first, second = entries
    box.submit_job_tags(first[0], TAGS, analysis_version=first[1])
    with pytest.raises(InvariantError, match="tagging budget"):
        box.submit_job_tags(second[0], TAGS, analysis_version=second[1])
    assert feed.store.is_tagged(first[0])
    assert not feed.store.is_tagged(second[0])
