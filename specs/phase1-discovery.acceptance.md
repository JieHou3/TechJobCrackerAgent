# Phase 1 evidence workflow

Run each command through the project interpreter with `-m intent_job_agent.workspace discovery`. Supply `--config` with the isolated pilot settings. File arguments below are local to that data directory.

| Command | Evidence and limits |
| --- | --- |
| `schedule status --catalog boards.yaml` | Check the task action and last tick separately. A legacy tick has no runtime proof. |
| `plan --catalog boards.yaml` | Inspect the high-priority cohort, measured peak cost and unknowns. |
| `coverage --catalog boards.yaml --day YYYY-MM-DD` | Review each source and the seven-day scheduled denominator ending on the specified date. |
| `matrix --limit 100 --offset 0` | Review recent local title matches. An observed posting can predate the search window. Follow split offsets until exhausted. |
| `expansion --catalog boards.yaml --pool pool.yaml` | Inspect cumulative cohorts and blocking evidence. No task or catalog changes. |
| `freeze --file independent-a.json --facts facts.yaml` | Capture a new audit folder. Omit the optional facts file when unavailable. |
| `acceptance --catalog boards.yaml --sample-a discovery-audits/audit-... --sample-b discovery-audits/audit-...` | Verify both manifests, overlap, recall, latency, duplicates and missing evidence. Omit absent rounds to see pending checks. |

## Sampling

Before changing company targets, choose an independent sample from public sources. Preserve the public URL and observation evidence, confirm that the job was open and in scope, and identify the intended board scope and stable publishing ID using the provider rules. Never draw the denominator from the discovery database. Use the observations schema in discovery_audit.py without a cutoff. The freeze command adds its own cutoff, checks the current version against the job and analysis queue, and writes a new directory. It refuses retrospective captures. Store each original directory privately and compare later fixes on a disjoint second sample.

Use visible_at only for a demonstrated independent timestamp. For a last-absent and first-present pair, supply absent_at and visible_at together. Do not substitute updated_at. Event times recorded at capture verify availability at that instant. They cannot establish an earlier review time. Report overtime, unknown and overnight records separately.

The automated report deliberately leaves independent sampling provenance, state coverage and unchanged-round model usage for human verification. Repeated job IDs are a proxy for repeated recommendations. Cross-ID duplicates still require comparison. The stable seven-day window restarts after changing code, the interpreter, the catalog or effective settings. Keep the previous run evidence.
