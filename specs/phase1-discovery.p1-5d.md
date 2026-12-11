# P1.5d · Synthetic discovery capacity

A sweep now reuses its in-process matching index across source transactions. The index is invalidated when SQLite observes connection changes outside the known write scope or a requisition change requires reconstruction. A concurrent legacy write remains visible to the next board.

## Acceptance

- Windows, 16 logical processors, AMD64 Family 25 Model 117, Python 3.13.12, pinned uv.lock. Results measure the elapsed collector path including synthetic payload parsing, SQLite and reporting.
- Baseline warm-up before optimization: 25 boards and 6,250 jobs took 8.61 seconds on the first run and 9.50 seconds on the second.
- After optimization, 200 synthetic boards with 50,000 unique jobs took 52.88 seconds initially and 39.16 seconds on an unchanged second run. Peak process working set was 333,168,640 bytes, about 318 MiB.
- Initial run produced 50,000 events and 50,000 analysis tasks. No additional event or task was created by the second run. The 400 HTTP calls were handled by an in-process mock, with zero public requests or model calls.
- Reproduce with uv run python scripts/benchmark_discovery.py. The benchmark creates and removes its own temporary SQLite database. These numbers are synthetic capacity data, separate from business coverage or continuous unattended acceptance.
- Locked dependencies, Ruff, formatting, and all 68 focused Windows tests passed.
