# P1.4a · Eligibility evidence · 2026-12-11

- Implemented a read-only local CLI that evaluates current official posting versions against explicit local facts. Each result includes the job URL, source, version, original quotation, rule version, and fact fingerprint. The report neither updates labels nor initiates applications.
- Synthetic cases cover existing work authorization versus future sponsorship, ambiguous exemptions, citizenship or residency alternatives, active versus obtainable clearance, ambiguous levels and remote locations, educational alternatives, internship return requirements, and withholding stale evidence when current detail is missing.
- Real-data acceptance: screened 1,000 postings in an isolated copy of the previously verified 40-board dataset. Using test facts, the program reported 634 needs review, 361 excluded, and 5 potentially eligible. All 1,000 had a source version; these are rule outputs rather than individually reviewed eligibility judgments or measured accuracy.
- Review cases remain open for judgment, especially numeric job levels, experience and degree alternatives, export-control wording, and specific internship eligibility. Screening requires no model or public network.
- Windows verification: 92 focused tests passed, including seven eligibility cases. Ruff and formatting checks passed.
