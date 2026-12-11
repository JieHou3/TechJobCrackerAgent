# P1.2d · Curated lead imports · 2026-12-11

| Public snapshot | Input rows | Accepted leads | Matched official records | Needs review |
| --- | ---: | ---: | ---: | ---: |
| [New Grad Positions](https://github.com/SimplifyJobs/New-Grad-Positions/blob/e6c4cf6d51693d82588633953c72af32d5762417/.github/scripts/listings.json) | 18,087 | 3,065 | 39 | 3,026 |
| [Summer 2027 Internships](https://github.com/SimplifyJobs/Summer2027-Internships/blob/c522fec8217642102b7823eb15c07593a479a94c/.github/scripts/listings.json) | 18,035 | 5,037 | 138 | 4,899 |

- Live acceptance: downloaded the two pinned GitHub JSON snapshots and imported them via the normal CLI into an isolated copy of the previously verified 40-board database. The same internship revision replayed without inserting a new snapshot. The source file may include internships in other terms, non-US listings, or aged records; the accepted counts are supplemental leads before eligibility checks.
- Input validation ignored inactive rows and rejected 11 visible new-grad rows and 26 visible internship rows that failed validation. Rows missing an exact official URL match remain reviewable leads.
- Windows acceptance: 78 focused tests passed, including six curated test cases. Ruff checks and the formatting check passed. No paid provider, model calls, or applicant website requests were needed.
- Known gap: scheduled retrieval of curated feeds and search-provider credentials are outside this slice. Upcoming scheduler work covers official boards. Source counts are not a claim of comprehensive US coverage.
