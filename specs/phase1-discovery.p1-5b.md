# P1.5b · Independent holdout reconciliation

The offline discovery audit command reads a local JSON holdout and compares canonical public links with the official discovery ledger. It reports candidate provenance and uncertainty, deduplicates identical links, and reserves the denominator for confirmed open postings judged in the discovery scope. The metric is exact-link matching in this sample. Equivalent postings with unlinked alternative URLs still need manual review.

## Acceptance on 2026-12-11

- Locked dependencies, both Ruff checks and 74 focused Windows tests passed. Synthetic tests cover hit, miss, normalization, uncertain status, contradictory evidence and invalid records.
- Constructed a 24-row holdout from pinned public [new-grad](https://github.com/SimplifyJobs/New-Grad-Positions/blob/e6c4cf6d51693d82588633953c72af32d5762417/.github/scripts/listings.json) and [internship](https://github.com/SimplifyJobs/Summer2027-Internships/blob/c522fec8217642102b7823eb15c07593a479a94c/.github/scripts/listings.json) snapshots. Select up to three distinct employers in each of the four role families for each stream, in descending source-reported posting-date order, using title and US location hints before consulting the pilot ledger. These hints build a candidate list, not a verified eligibility label.
- Confirmed one open role within the discovery scope, the [NewsBreak new-grad data infrastructure role](https://job-boards.greenhouse.io/newsbreak/jobs/4735078006). Its official link was not found in the pilot ledger and its board was not configured. Employer-specific start-date and sponsorship fit remains unverified. Two rows were excluded from the sampled scope and 21 remain pending. One confirmed observation is insufficient to meet the audit target of 120.
- The holdout was never imported into the pilot ledger. The samples, evidence and full comparison report are local only.

Copy the [synthetic format example](../docs/examples/discovery-audit.example.json) into the configured data directory and replace it with independently collected evidence. Then run:

~~~powershell
uv run intent-job-agent discovery audit --config PATH --file holdout.json
~~~
