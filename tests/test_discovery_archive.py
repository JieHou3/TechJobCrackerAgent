"""Synthetic T60 immutable archive and observed readiness."""

import json
from pathlib import Path

import pytest

from intent_job_agent.domain import InvariantError

from . import test_incremental_discovery as samples
from .test_discovery_audit import frozen
from .test_discovery_tagging import TAGS, toolbox

feed_fixture = samples.feed


def test_capture_is_append_only_and_requires_actual_version_tags(feed):
    from intent_job_agent.discovery_archive import capture

    box = toolbox(feed)
    feed.run(synthetic=[samples.posting(1, title="New Grad ML Engineer")])
    [job] = feed.store.jobs()
    path = frozen(feed, 1)
    with pytest.raises(InvariantError, match="cutoff"):
        capture(feed.store.settings, path.name)
    doc = json.loads(path.read_bytes())
    del doc["cutoff"]
    path.write_text(json.dumps(doc))
    first = capture(feed.store.settings, path.name)
    assert first["saved"] == first["screened"] == 1 and first["reviewable"] == 0
    report = path.parent / first["folder"] / "report.json"
    data = report.read_bytes()
    box.submit_job_tags(job.id, TAGS, analysis_version=box.show_job(job.id, for_tagging=True)["analysis_version"])
    second = capture(feed.store.settings, path.name)
    assert second["folder"] != first["folder"] and second["reviewable"] == 1
    assert data == report.read_bytes()
    assert Path(path.parent / first["folder"] / "manifest.json").is_file()
    feed.run(synthetic=[samples.posting(1, title="Senior ML Engineer")])
    third = capture(feed.store.settings, path.name)
    assert third["saved"] == 1 and third["screened"] == third["reviewable"] == 0
