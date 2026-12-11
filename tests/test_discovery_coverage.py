"""Synthetic evidence for report denominators and export safety."""

from datetime import date

import httpx

from intent_job_agent.discovery_coverage import html_report, read_coverage

from . import test_incremental_discovery as samples
from .test_incremental_discovery import BOARD, SECOND, posting

feed_fixture = samples.feed


def test_latest_outcome_and_complete_snapshot_are_distinct(feed):
    root = feed.store.path.parent
    (root / "boards.yaml").write_text(
        "boards:\n- provider: greenhouse\n  board: synthetic\n  company: '<script>bad</script>'\n"
        "- provider: greenhouse\n  board: synthetic-second\n",
        encoding="utf-8",
    )
    feed.run(BOARD, SECOND, synthetic=[posting(1)], **{"synthetic-second": []})
    feed.run(BOARD, SECOND)
    day = date(2026, 1, 5)
    report = read_coverage(feed.store.settings, None, day)
    assert report["outcome"] == "complete"
    assert report["totals"]["complete"] == 2
    assert report["events"].get("new", 0) == 0
    assert len(report["search_cells"]) == 12
    assert all(cell["status"] == "not_run" for cell in report["search_cells"])
    assert "<script>" not in html_report(report)
    assert "&lt;script&gt;bad&lt;/script&gt;" in html_report(report)

    feed.run(BOARD, SECOND, synthetic=httpx.Response(429))
    report = read_coverage(feed.store.settings, None, day)
    assert report["outcome"] == "partial"
    assert report["totals"]["rate_limited"] == 1
    assert report["totals"]["ever_complete_in_window"] == 2

    previous = read_coverage(feed.store.settings, None, date(2026, 1, 4))
    assert previous["outcome"] == "not_run"
    assert previous["totals"]["configured"] == 2


def test_all_failed_does_not_mean_zero_results(feed):
    (feed.store.path.parent / "boards.yaml").write_text(
        "boards: [{provider: greenhouse, board: synthetic}]", encoding="utf-8"
    )
    feed.run(synthetic=httpx.Response(503))
    report = read_coverage(feed.store.settings, None, date(2026, 1, 5))
    assert report["outcome"] == "failed"
    assert report["totals"]["complete"] == 0
    assert report["sources"][0]["received"] is None
