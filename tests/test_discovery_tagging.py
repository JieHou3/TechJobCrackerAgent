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


@pytest.mark.parametrize("problem", ["missing", "detail", "queue", "conflict"])
def test_unavailable_version_cannot_use_old_recommendation(feed, problem):
    box = toolbox(feed)
    first = posting(1, title="Machine Learning Engineer")
    feed.run(synthetic=[first])
    job = feed.store.jobs()[0]
    version = box.show_job(job.id, for_tagging=True)["analysis_version"]
    box.submit_job_tags(job.id, TAGS, analysis_version=version)
    assert box._tagged_pool()[1]
    if problem == "missing":
        feed.run(synthetic=[])
    elif problem == "detail":
        feed.run(synthetic=[posting(1, title="Senior ML Engineer", text="")])
    elif problem == "queue":
        with feed.store.db:
            feed.store.db.execute("DELETE FROM analysis_queue")
    else:
        feed.run(synthetic=[first, posting(2)])
        with feed.store.db:
            feed.store.db.execute("UPDATE job_observations SET job_id=?", (job.id,))
    assert not box._tagged_pool()[1]
    with pytest.raises(InvariantError):
        box.show_job(job.id, for_tagging=True)
    assert not box._apply_postings({})
    if problem in {"missing", "detail"}:
        feed.run(synthetic=[first])
        assert box._tagged_pool()[1]
        assert box.get_fetch_status()["tagged_today"] == 1


def test_cached_selection_marks_old_versions_and_preserves_number(feed):
    box = toolbox(feed)
    feed.run(synthetic=[posting(1, title="Machine Learning Engineer")])
    job = feed.store.jobs()[0]
    box.submit_job_tags(job.id, TAGS, analysis_version=box.show_job(job.id, for_tagging=True)["analysis_version"])
    day = "2026-01-05"
    feed.store.save_selection(day, [(job.id, "recommended")])
    feed.run(synthetic=[posting(1, title="Senior ML Engineer", text="")])
    [row] = box.select_today(day)["jobs"]
    assert row["n"] == 1 and row["slot"] == "needs_review" and row["reason"] == "detail_pending"
    assert feed.store.selection(day)[0][1] == "recommended"
    assert box.get_fetch_status()["incremental"]["historical_review"] == 1
    assert not box._apply_postings({})

    [previous] = box._apply_postings({job.id: {"status": "pending"}})
    assert not previous.offered and not previous.listed
    assert previous.listings[0].id == job.id


def test_incremental_claim_expires_and_fences_old_worker(feed, monkeypatch):
    from intent_job_agent import discovery_tagging as tagging

    box = toolbox(feed)
    feed.run(synthetic=[posting(42)])
    monkeypatch.setattr(tagging, "_now", lambda: 1000)
    [first] = box.list_untagged_jobs(brief=True, claim=True)["jobs"]
    assert box.list_untagged_jobs(brief=True, claim=True)["jobs"] == []
    jid = first["job_id"]
    with pytest.raises(InvariantError, match="claim"):
        box.submit_job_tags(jid, TAGS, analysis_version=first["analysis_version"])
    monkeypatch.setattr(tagging, "_now", lambda: 99999)
    [second] = box.list_untagged_jobs(brief=True, claim=True)["jobs"]
    assert second["claim_id"] != first["claim_id"]
    with pytest.raises(InvariantError, match="claim"):
        box.submit_job_tags(jid, TAGS, analysis_version=first["analysis_version"], claim_id=first["claim_id"])
    for _ in range(2):
        box.submit_job_tags(jid, TAGS, analysis_version=second["analysis_version"], claim_id=second["claim_id"])
    assert box.get_fetch_status()["tagged_today"] == 1
    assert box.list_untagged_jobs(brief=True, claim=True)["jobs"] == []


def test_new_version_does_not_wait_for_old_claim(feed):
    box = toolbox(feed)
    feed.run(synthetic=[posting(42)])
    [first] = box.list_untagged_jobs(brief=True, claim=True)["jobs"]
    feed.run(synthetic=[posting(42, text="Different content")])
    [second] = box.list_untagged_jobs(brief=True, claim=True)["jobs"]
    assert second["analysis_version"] != first["analysis_version"]
    with pytest.raises(InvariantError):
        box.submit_job_tags(
            first["job_id"], TAGS, analysis_version=second["analysis_version"], claim_id=first["claim_id"]
        )
