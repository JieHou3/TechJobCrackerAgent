# P1.5a · Daily discovery coverage

The local CLI reads one SQLite snapshot and renders JSON or HTML for a calendar date in the configured timezone. The report distinguishes planned, configured, recorded, complete, incomplete, failed, paused and deferred sources. It shows the latest outcome and whether a full snapshot was seen during the day. Employer totals deduplicate catalog company IDs. Source-family counts can overlap. Planned geographies and LinkedIn query cells are not measured coverage; a recorded manual check can legitimately return zero.

## Acceptance on 2026-12-11

Locked dependency sync, Ruff, formatting, and 158 focused Windows tests passed in UTF-8 mode.

- Synthetic fixtures verify a completed board with zero results, all failed, partial completion after a rate limit, catalog-day boundaries, and HTML escaping.
- Read-only run on the isolated Windows pilot recorded all 40 configured public boards complete from a 50-entry inventory. The day had 8,879 baseline events and 1,808 additional source observations. These are ledger events with different meanings. The report showed 0 of 12 recorded manual searches.
- The pilot snapshot had one successful scheduling slot on one observed date. Seven days of unattended coverage and independent recall remain open.
- No model or network call was used to generate the reports, and the regular job-search workspace was not read for this acceptance.

Generate an offline report with the following command and redirect stdout to a UTF-8 file. Change the format to json for machine-readable output.

~~~powershell
uv run intent-job-agent discovery coverage --config PATH --catalog discovery-catalog.yaml --day 2026-12-11 --format html
~~~
