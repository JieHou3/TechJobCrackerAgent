"""Read-only coverage through the MCP tool entry point."""

import asyncio

from intent_job_agent.mcp_server import build_server
from intent_job_agent.tools import Toolbox

from . import test_incremental_discovery as samples
from .test_incremental_discovery import posting

feed_fixture = samples.feed


def test_mcp_discovery_coverage_uses_the_local_ledger_and_default_summary(feed):
    (feed.store.path.parent / "boards.yaml").write_text(
        "boards: [{provider: greenhouse, board: synthetic}]", encoding="utf-8"
    )
    feed.run(synthetic=[posting(1)])
    box = Toolbox(feed.store.settings, feed.store, feed.store.path.parent, feed.client)
    server = build_server(box, profile="scheduled")
    tools = {item.name: item for item in asyncio.run(server.list_tools())}
    assert tools["get_discovery_coverage"].annotations.read_only_hint
    assert not tools["get_discovery_coverage"].annotations.open_world_hint
    before = feed.store.db.total_changes
    summary = box.get_discovery_coverage(day="2026-01-05")
    assert summary["totals"]["complete"] == 1
    assert summary["sources"] == [] and summary["sources_truncated"] == 0
    detail = box.get_discovery_coverage(day="2026-01-05", limit=1)
    assert len(detail["sources"]) == 1
    assert feed.store.db.total_changes == before
    assert len(feed.requests) == 1
