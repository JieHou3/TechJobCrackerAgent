"""Synthetic replay of a late start and missing tail."""

from datetime import UTC, datetime

from intent_job_agent.config import DiscoverySchedule
from intent_job_agent.workbench_web import timeline


def test_missing_tail():
    now = datetime(2026, 12, 21, 6, tzinfo=UTC)
    ticks = [(f"2026-12-21T0{i // 2}:{i % 2 * 30:02}:00.000000+00:00", "success") for i in range(6)]
    slots = timeline(now, DiscoverySchedule(), ticks)
    assert len(slots) == 25
    assert [state for _, state in slots] == ["missing"] * 16 + ["success"] * 6 + ["missing"] * 3
    assert timeline(now.replace(hour=1), DiscoverySchedule(), [])[-1][1] == "future"


def test_compare_unrated():
    from intent_job_agent.workbench_prep import compare

    rows = [dict(post=str(i), title="ML", company="X", priority="review", audit=None) for i in range(21)]
    rows[-1].update(priority="priority", audit="missed")
    diff = compare(rows)
    assert diff["baseline"]["unknown"] == 20
    assert diff["candidate"]["positive"] == 1
    assert diff["entered"] == ["X · ML · 20"]
    assert diff["left"] == ["X · ML · 19"]


def test_company_topic_links():
    from intent_job_agent.workbench_web import lead_link

    hosts = {"Example": "careers.example.com"}
    row = dict(
        company="Example", title="Data Scientist Intern", locations=["Chicago, IL"], url="https://careers.example.com/x"
    )
    assert lead_link(row, hosts) == row["url"]
    for changes in [
        dict(company="Other"),
        dict(title="Senior Data Scientist"),
        dict(title="Account Executive"),
        dict(locations=["London, UK"]),
        dict(url="https://careers.example.com.example.org/x"),
    ]:
        assert not lead_link(row | changes, hosts)
