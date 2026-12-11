# P1.2c · Workday acceptance · 2026-12-11

- Scope: employer-specific public Workday boards using the same discovery ledger as the other direct sources.
- Windows verification: 135 focused tests passed. Synthetic responses exercised complete pagination, multi-location details, per-run detail budgets, legacy URL identity, malformed and oversized responses, and preservation of offers and watermarks following a partial collection or rate limit.
- Live verification: NVIDIA returned a first page with 20 positions and a source-reported total of 2,000. A subsequent page returned HTTP 429. Intel also failed to complete pagination. Applied Materials returned HTTP 429. These three boards stay disabled in the example catalog.
- Result: adapter accepted with synthetic coverage and partial public-source evidence. No Workday company is counted toward complete coverage. The 40 enabled direct sources in the example catalog retain their previous verification evidence.
