"""Synthetic monotonic rollout cohorts and missing-evidence gates."""

from datetime import date, timedelta

from intent_job_agent.source_catalog import Catalog

from . import test_incremental_discovery as samples
from .test_source_catalog import source

feed_fixture = samples.feed


def test_monotone_batches_never_promote_blocked_or_replace_control():
    from intent_job_agent.discovery_expansion import batches

    def item(i):
        return source(
            company_id=f"firm-{i}",
            board=f"firm{i}",
            verification_url=f"https://boards-api.greenhouse.io/v1/boards/firm{i}/jobs",
        )

    control = Catalog.model_validate({"sources": [item(i) for i in range(40)]})
    pool = Catalog.model_validate(
        {"sources": [item(i) for i in range(201)] + [item(222) | {"verification_status": "blocked"}]}
    )
    result = batches(control, pool)
    assert [len(c) for c in result] == [40, 80, 120, 201]
    for a, b in zip(result, result[1:], strict=False):
        assert b[: len(a)] == a
    assert all(s.company_id != "firm-222" for s in result[-1])


def test_expansion_is_read_only_and_missing_costs_block_growth(feed):
    import yaml

    from intent_job_agent.discovery_expansion import expansion, rotation

    root = feed.store.path.parent
    (root / "board.yaml").write_text(yaml.safe_dump({"sources": [source()]}))
    result = expansion(feed.store.settings, "board.yaml", "board.yaml")
    assert not result["ready"] and "unmeasured" in result["blockers"]
    assert not feed.requests
    days = [rotation(date(2026, 12, 7) + timedelta(days=i)) for i in range(7)]
    states = [s for day in days for s in day["states"]]
    assert len(states) == len(set(states)) == 51 and "DC" in states
    assert all("unknown" in day["fallbacks"] for day in days)


def test_shared_job_identity_blocks_expansion(feed):
    from intent_job_agent.discovery_expansion import blockers_for_ledger

    feed.run(synthetic=[samples.posting(1), samples.posting(2)])
    db = feed.store.db
    assert not blockers_for_ledger(db)
    db.execute("UPDATE job_observations SET job_id='collapsed'")
    assert "shared_identity" in blockers_for_ledger(db)
