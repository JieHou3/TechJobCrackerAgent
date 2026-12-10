# Greenhouse application review in the fork

An interactive Codex or Claude user can prepare the public application questions for one stored Greenhouse job. The user sees the source, question groups, required flags, field choices, consent information and a per-question review list. Public employer text is untrusted data. Unknown eligibility, work authorization, export restrictions and graduation questions require the applicant's judgment. The operation makes one public GET, with a fixed HTTPS origin, explicit timeout, no redirect and the existing network guard. It never needs applicant documents, a model subprocess or a browser.

The first preparation saves a dated local SQLite version. Reopening the packet uses the cache. An explicit refresh checks the API again. Each distinct consecutive form has a new numbered version, including reversions. Malformed, inaccessible and unavailable forms return errors while older versions remain accessible. The original board and posting identity must be verified, including for postings imported before the provider ID was stored. Versions preserve source field groups and employer options. Browser-only fields may also exist.

The applicant can correct a question's review disposition in the current version. Decisions are append-only, use an expected revision to detect simultaneous changes, and record no answer text. A required question cannot be skipped. Historical views reproduce that version and its decisions. Preparing and reviewing never changes submission status, triggers another application, or supplies consent. Live form filling is a separate stage.

On Windows the existing board importer records the worker identity using its PID and native process creation time. Recovery treats an inaccessible process as possibly alive. Process identity does not grant control over application browser processes.

Synthetic acceptance cases cover the MCP tools, prior jobs, a retry after 429, unrelated or malformed postings, stale revisions, optional questions and form changes.
