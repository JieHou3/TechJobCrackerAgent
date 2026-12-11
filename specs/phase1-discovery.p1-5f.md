# P1.5f · Publication timing evidence

Daily coverage separates first-snapshot backlog from genuinely new first detections. Timing uses the publication timestamp preserved in the immutable first-observation event. Only a source timestamp with a clock, timezone and nonnegative delay is accepted. Date-only, relative, update-only, missing and inconsistent timestamps are counted outside the timing sample. This is a publication-based approximation. Independent first-visibility timing remains unavailable.

## Acceptance on 2026-12-11

- Locked dependencies, Ruff, formatting and 49 focused Windows tests passed. The synthetic case exercises a date-only label, a relative label, no timezone, missing publication, update-only data and a later source publication. It also verifies that modifying a subsequently observed publication timestamp cannot change the baseline timing.
- The 40-company isolated pilot had 8,879 baseline job events, 1,434 with measurable source timestamps, and zero newly detected canonical jobs at the report snapshot. Consequently the fresh-job report makes no numerical latency or service-level claim.
- The local JSON and HTML reports were refreshed from the isolated pilot. Their business-window evidence comprised one successful collection and one not-due slot on the first observed date.
