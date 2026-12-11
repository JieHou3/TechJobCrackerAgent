# P1.5g · Repeatable verified source expansion

The verification script selects candidate employers from local public curated snapshots. Dry-run mode is offline. Explicit verify mode uses the normal collector, bounded selection, host request spacing and complete snapshot validation. Each accepted board must match at least one seed posting identity in that same official tenant. Alternate official Greenhouse hostnames and standard application URL suffixes share their ATS posting key. A candidate also needs conservative company/tenant name agreement.

## Acceptance on 2026-12-11

- Used the two pinned public snapshots listed in [the holdout acceptance](phase1-discovery.p1-5b.md) as a source-discovery corpus after the separate original holdout run. Source selection here does not measure holdout recall.
- Found 135 distinct candidate employers outside the existing inventory under these rules. Verified the first 90. All read successfully and 88 matched at least one seed posting. Excluded Atoms and Meshy because their official responses did not corroborate a seed posting.
- The 88 admitted boards supplied 4,577 public source observations and 142 matching seed postings. The sample catalog now has 155 verified employers, with 112 AI, 61 applied, 49 industrial and 64 data-platform designations; role families overlap.
- Locked dependencies, Ruff, formatting and 31 focused Windows tests passed. Synthetic tests cover alternate sites, application suffixes, unknown hosts, false company labels and duplicate links.
- The original scheduled pilot remains at 40 separately configured employers. The 200-company target, independent 120-job holdout and seven-day run evidence remain separate acceptance gates.

For a repeat run, use uv run python scripts/verify_discovery_catalog.py with --inventory and one or more --snapshot files. Only add --verify when official board reads are authorized.
