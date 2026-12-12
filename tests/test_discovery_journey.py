"""Synthetic T61. Real local services, fake network and deterministic tag responses."""

import json
from contextlib import closing
from datetime import timedelta

import pytest

from intent_job_agent.discovery_audit import read_audit
from intent_job_agent.discovery_eligibility import read_eligibility
from intent_job_agent.discovery_store import scope_key
from intent_job_agent.store import Store
from intent_job_agent.tools import Toolbox

from . import test_discovery_leads as leads
from . import test_incremental_discovery as samples
from .test_discovery_audit import row
from .test_discovery_tagging import toolbox
from .test_incremental_discovery import posting

feed_fixture = samples.feed


@pytest.mark.parametrize("reverse", [False, True])
def test_shared_number_to_review_after_restart(feed, reverse):
    box = toolbox(feed)
    day = "2026-01-05"
    settings = feed.store.settings
    root = feed.store.path.parent
    director = posting(1, title="Sales Director", req="shared")
    intern = posting(2, title="ML Engineer Intern", req="shared")
    canada = posting(3, title=intern["title"], req="shared") | {"location": {"name": "Toronto, Canada"}}
    grad = posting(4, title="New Grad ML Engineer", req="shared")
    url = intern["absolute_url"]

    def sweep(current):
        jobs = [director, intern, canada, current]
        feed.run(synthetic=jobs[::-1] if reverse else jobs)

    def eligible():
        return {x["url"]: x for x in read_eligibility(settings, None, 100)["results"]}

    feed.run(synthetic=[director])
    leads.ingest(feed.store, leads.parse({"url": leads.LINK, "official_url": url}), feed.now)
    sweep(grad)
    paths = eligible()
    assert len(paths) == 4
    assert paths[canada["absolute_url"]]["status"] == "excluded"
    assert paths[url]["status"] != "excluded"
    us = paths[url]["job_id"]
    ng = paths[grad["absolute_url"]]["job_id"]
    assert leads.status(feed.store.db)["leads"][0]["job_id"] == us
    work = box.list_untagged_jobs(brief=True, claim=True)["jobs"]
    assert {us, ng}.issubset({j["job_id"] for j in work})
    for item in work:
        key = item["job_id"]
        version = box.show_job(key, for_tagging=True)["analysis_version"]
        tags = ["role.ml_engineering", "specialty.ai_infra"] if key in (us, ng) else []
        box.submit_job_tags(key, tags, analysis_version=version, claim_id=item["claim_id"])
    first = {j["job_id"]: j for j in box.select_today(day)["jobs"]}
    assert {us, ng}.issubset(first)
    changed = posting(4, title="Senior ML Engineer", req="shared", text="")
    sweep(changed)
    assert next(j for j in box.select_today(day)["jobs"] if j["job_id"] == ng)["slot"] == "needs_review"
    changed["content"] = "<p>Manage a team of ML engineers.</p>"
    sweep(changed)
    sweep(changed)
    assert eligible()[grad["absolute_url"]]["status"] == "excluded"
    box_before_restart = box
    restarted = Store(feed.store.path, settings)
    with closing(restarted.db):
        box = Toolbox(settings, restarted, root, feed.client)
        after = {j["job_id"]: j for j in box.select_today(day)["jobs"]}
        assert after[ng]["slot"] == "needs_review" and after[ng]["n"] == first[ng]["n"]
        assert after[us]["slot"] == "recommended"
        assert not box.list_untagged_jobs(brief=True)["jobs"]
        assert box.get_fetch_status()["tagged_today"] == len(work)
        listed = box.build_apply_list(day)["jobs"]
        assert [(j["job_id"], j["url"]) for j in listed] == [(us, url)]
    sample = root / "journey.json"
    target = row(
        url, scope=scope_key(samples.BOARD), post_id=paths[url]["post_id"], location="Seattle, WA", stream="intern"
    )
    sample.write_text(json.dumps(dict(cutoff=feed.now.isoformat(), observations=[target, target])))
    result = read_audit(settings, sample.name)["stages"]
    assert result["denominator"] == result["saved"] == 1
    assert result["reviewable"] == 0  # No independent review receipt was provided.

    feed.run(synthetic=[director, canada, changed])
    feed.now += timedelta(minutes=settings.discovery.missing_grace_minutes + 1)
    feed.run(synthetic=[director, canada, changed])
    assert not feed.store.is_open(feed.store.job(us))
    repost = posting(5, title=intern["title"], req="shared")
    feed.run(synthetic=[director, canada, changed, repost])
    new = eligible()[repost["absolute_url"]]["job_id"]
    assert new != us and not feed.store.is_tagged(new)
    assert us in feed.store.applications() and new not in feed.store.applications()
    assert {j["job_id"] for j in box_before_restart.list_untagged_jobs(brief=True)["jobs"]} == {new}


def test_complete_review_can_find_every_omitted_posting(feed):
    box = toolbox(feed)
    feed.run(
        synthetic=[
            posting(i, title=f"New Grad ML Engineer Team {i}", text=f"Project {i} training systems.") for i in range(13)
        ]
    )
    work = box.list_untagged_jobs(limit=20, brief=True)["jobs"]
    assert len(work) == 13
    for job in work:
        key = job["job_id"]
        version = box.show_job(key, for_tagging=True)["analysis_version"]
        box.submit_job_tags(key, ["role.ml_engineering", "specialty.ai_infra"], analysis_version=version)
    today = box.select_today("2026-01-05")["jobs"]
    shown = {j["job_id"] for j in today}
    assert len(shown) == 10
    missing = {j["job_id"] for j in work} - shown
    paths = {}
    cursor = None
    while True:
        page = read_eligibility(feed.store.settings, None, 4, cursor=cursor)
        for entry in page["results"]:
            assert entry["post_id"] not in paths
            paths[entry["post_id"]] = entry
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(paths) == 13
    assert {p["job_id"] for p in paths.values() if p["job_id"] not in shown} == missing
    assert all(p["url"] == feed.store.job(p["job_id"]).url for p in paths.values())
