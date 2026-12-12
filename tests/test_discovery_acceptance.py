"""Synthetic independent holdout and missing evidence checks."""

import json
from pathlib import Path

import pytest

from intent_job_agent.domain import InvariantError

from . import test_incremental_discovery as samples
from .test_discovery_audit import frozen

feed_fixture = samples.feed


def test_duplicate_denominator_and_unknown_evidence():
    from intent_job_agent.discovery_acceptance import duplicates

    assert duplicates([])["fraction"] is None
    assert duplicates(["a", "a", "b", "b", "b"])["fraction"] == 3 / 5


def test_archives_require_disjoint_holdouts_and_checksums(feed):
    from intent_job_agent.discovery_acceptance import compare
    from intent_job_agent.discovery_archive import capture

    feed.run(synthetic=[samples.posting(1)])
    path = frozen(feed, 2)
    doc = json.loads(path.read_bytes())
    del doc["cutoff"]
    path.write_text(json.dumps(doc))
    settings = feed.store.settings
    first = capture(settings, path.name)["folder"]
    second = capture(settings, path.name)["folder"]
    result = compare(settings, first, second)
    assert result["overlap"] == 2 and not result["independent_candidates"]
    assert result["a"]["recall"] == 0.5 and result["a"]["by_role"]["ai"]["saved"] == 1
    assert not result["b"]["sufficient"]
    (path.parent / second / "report.json").write_bytes(b"{}")
    with pytest.raises(InvariantError):
        compare(settings, first, second)
    with pytest.raises(InvariantError):
        compare(settings, "../other", None)


def test_no_activity_is_not_acceptance(feed):
    from intent_job_agent.discovery_acceptance import readiness

    settings = feed.store.settings
    (Path(settings.storage.data_dir) / settings.discovery.boards_file).write_text("[]")
    result = readiness(settings, None)
    assert not result["passed"] and "seven_days" in result["missing"]
    assert result["duplicates"]["fraction"] is None
