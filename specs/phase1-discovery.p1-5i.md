# P1.5i · Seven-day schedule evidence denominator

The schedule section now includes seven calendar days ending on the report date. Each date has planned slots, slots already elapsed, persisted occurrences and elapsed slots without records under the configured time zone and business window. A day with no record remains explicitly unknown. A full logged window measures scheduler records, not successful source reads.

## Acceptance on 2026-12-11

- Locked dependencies, Ruff, formatting and all 35 focused Windows tests passed. Synthetic evidence verifies a partly recorded business window, earlier unrecorded days and the repeated or nonexistent times on both daylight-saving transitions.
- Regenerated local JSON and HTML from the separate Windows pilot. At this snapshot, three of fourteen elapsed slots on the 25-slot day had records. One recorded collection completed all 40 boards and two were not due. Eleven elapsed slots lacked records. The report observed one date and zero fully logged business windows.
- Seven days of real running evidence are still required. The counts neither infer a specific outage cause nor certify any source-visibility target.
