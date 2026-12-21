"""Synthetic offline matrix evidence."""

from datetime import timedelta

from . import test_incremental_discovery as samples
from .test_incremental_discovery import posting

feed_fixture = samples.feed


def test_search_matrix_does_not_confuse_title_matches_with_fresh_posts(feed):
    from intent_job_agent.discovery_matrix import search

    feed.run(
        synthetic=[
            posting(i, title=title)
            for i, title in enumerate(
                [
                    "Machine Learning Engineer I",
                    "Machine Learning Engineer III",
                    "AI Engineer Intern",
                    "AI Engineer Internal Tools",
                    "ML Engineer - Co-op",
                    "Data Scientist New Grad",
                ]
            )
        ]
    )
    result = search(feed.store.settings, limit=1, now=feed.now)
    cells = {c["id"]: c for c in result["cells"]}
    assert len(cells) == 12 and result["two_paths"] == 0
    assert cells["ai.intern"]["total"] == 2
    assert cells["ai.new_grad"]["total"] == 1
    assert cells["ai.broad"]["saturated"] and cells["ai.broad"]["splits"]
    assert cells["ai.intern"]["rows"][0]["paths"] == ["official"]
    assert cells["applied.new_grad"]["total"] == 1
    assert len(feed.requests) == 1
    late = search(feed.store.settings, limit=10, now=feed.now + timedelta(days=4))
    assert not any(c["paths"] for c in late["cells"])


def test_empty_ledger_is_not_coverage(feed):
    from intent_job_agent.discovery_matrix import search

    result = search(feed.store.settings, limit=5, now=feed.now)
    assert all(not c["paths"] and c["total"] == 0 for c in result["cells"])


def test_intern_snapshot_cannot_count_as_new_grad_path(feed):
    from intent_job_agent.discovery_matrix import search

    from .test_discovery_curated import ingest, row, snapshot

    job = posting(1, title="AI Engineer Intern")
    feed.run(synthetic=[job])
    data = snapshot(feed.store.path.parent / "listings.json", [row(title=job["title"], url=job["absolute_url"])])
    ingest(feed.store, "internship", "a" * 40, data, feed.now)
    result = search(feed.store.settings, limit=10, now=feed.now)
    cells = {c["id"]: c for c in result["cells"]}
    assert cells["ai.new_grad"]["paths"] == ["official"]
    assert cells["ai.intern"]["total"] == 1
    assert cells["ai.intern"]["rows"][0]["paths"] == ["official", "curated"]


def test_local_matrix_recovers_discipline_and_duties(feed):
    from intent_job_agent.discovery_matrix import search

    feed.run(
        synthetic=[
            posting(1, title="Data Science Intern"),
            posting(2, title="Software Engineer Intern", text="Develop and maintain data pipelines."),
        ]
    )
    cells = {c["id"]: c for c in search(feed.store.settings, limit=10, now=feed.now)["cells"]}
    assert cells["applied.intern"]["total"] == 1
    assert cells["data_platform.intern"]["total"] == 1


def test_paths_before_pagination(feed):
    from intent_job_agent.discovery_matrix import search

    from .test_discovery_curated import ingest, row, snapshot

    feed.run(synthetic=[posting(1, title="Data Engineer Intern"), posting(2, title="AI Engineer Intern")])
    data = snapshot(feed.store.path.parent / "topics.json", [row(title="AI Engineer Intern")])
    ingest(feed.store, "internship", "a" * 40, data, feed.now)
    result = search(feed.store.settings, limit=1, offset=99, now=feed.now)
    cells = {c["id"]: c for c in result["cells"]}
    assert result["two_paths"] == 2
    assert result["two_available"] > 2
    assert cells["ai.intern"]["rows"] == []
    assert cells["ai.intern"]["hits"] == {"official": 1, "curated": 1}
    assert cells["data_platform.intern"]["hit_paths"] == ["official"]
    assert cells["data_platform.intern"]["hits"]["curated"] == 0
