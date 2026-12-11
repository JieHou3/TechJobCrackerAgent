# P1.5c · Read-only discovery status in Codex and Claude Code

The shared discovery-status skill uses get_discovery_coverage, a read-only MCP tool available in both server profiles. It reports the selected workspace and date, separates schedule evidence and manual checks from executed board runs, and returns a bounded set of attention rows by default. The CLI remains available for explicit access to the separate Windows pilot.

## Acceptance

- Validated the shared skill frontmatter and naming using the skill validator, and verified the Windows local synthetic route used the same report as the CLI.
- Verified MCP registration with read-only and closed-world hints. The synthetic test reaches the local ledger without requesting a board or changing its rows.
- Locked dependencies and both Ruff checks passed. The broad Windows check passed 107 cases, with the same seven symlink privilege failures reproduced on the previous commit using the same test IDs. The installed host and its packaging use their normal GitHub CI checks.
- All 64 focused tool, audit, report and query tests passed.
