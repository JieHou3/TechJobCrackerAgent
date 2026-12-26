# Greenhouse application review in the fork

An interactive Codex or Claude user can prepare the public application questions for one stored Greenhouse job. The user sees the source, question groups, required flags, field choices, consent information and a per-question review list. Public employer text is untrusted data. Unknown eligibility, work authorization, export restrictions and graduation questions require the applicant's judgment. The operation makes one public GET, with a fixed HTTPS origin, explicit timeout, no redirect and the existing network guard. It never needs applicant documents, a model subprocess or a browser.

The first preparation saves a dated local SQLite version. Reopening the packet uses the cache. An explicit refresh checks the API again. Each distinct consecutive form has a new numbered version, including reversions. Malformed, inaccessible and unavailable forms return errors while older versions remain accessible. The original board and posting identity must be verified, including for postings imported before the provider ID was stored. Versions preserve source field groups and employer options. Browser-only fields may also exist.

The applicant can correct a question's review disposition in the current version. Decisions are append-only, use an expected revision to detect simultaneous changes, and record no answer text. A required question cannot be skipped. Historical views reproduce that version and its decisions. Preparing and reviewing never changes submission status, triggers another application, or supplies consent. Live form filling is a separate stage.

On Windows the existing board importer records the worker identity using its PID and native process creation time. Recovery treats an inaccessible process as possibly alive. Process identity does not grant control over application browser processes.

Synthetic acceptance cases cover the MCP tools, prior jobs, a retry after 429, unrelated or malformed postings, stale revisions, optional questions and form changes.

## P5b local workbench cross-check

In interactive review mode with résumé generation enabled, the operator can supply an existing local agent SQLite file with `--application-cache PATH`. After generating a draft, the reviewer can recheck its ticket and archived files against the current preparation and see the newest saved Greenhouse form for that exact posting. Only the server operator chooses the path. Use the same loopback, origin and session checks as the attachment endpoint. Read the cache in a single read-only transaction without migrations or network access.

Verify board, posting identity, source endpoint, job link, employer and title. Reject contradictory explicit posting identifiers. Show only recognized employer notice and option fields. Omit unsupported details with an explicit manual-review warning. Display saved time, form version, question groups, requirements, choices, employer notices, latest review dispositions and remaining required reviews as plain text alongside the draft identifier. A missing, unsupported, mismatched or invalid form gives no clearance. A stale ticket or changed file invalidates the joint check. Repeat the check to see later local revisions. Download remains independent. This snapshot never establishes live form currency, writes answers, grants consent, fills fields, uploads or submits.

## P5c Local follow-up list
The reviewer can flag a saved question for personal follow-up, clear the flag, filter flagged questions and inspect timestamped changes. The private workbench records only a snapshot fingerprint, question key, revision, flag and time. The scope includes posting, posting version and the current form summary, independent of draft regeneration. A form or cached disposition change starts a fresh list. Keep the application cache read-only. Require the P5b joint check, matching snapshot and revision for every edit. Never change answer readiness or consent. Reject stale, duplicate and malformed edits.

## P5d Interactive question retrieval
With --public-questions in local review and resume mode, show a separate manual control for one guarded public Greenhouse question lookup after draft generation. No automatic request, redirect, retry, free-form URL, application data or form submission. This mode cannot coexist with --application-cache. Store validated question versions in the private workbench database only. Recheck the current attachment before writing. Preserve the previous snapshot on failure. Reading the saved form and flagging questions remain offline.
Reject marked local-only workspaces before network access and conflicting live titles or posting links. Validate the joint view before committing. Network cooldowns are scoped to the private workbench directory, separate from discovery.

## P5e Focused review
Filter the visible snapshot by unresolved required questions or personal follow-ups. Switching views and expanding or collapsing all visible questions is local to the page. Keep counts, warnings and notices visible. Never change readiness, flags, or contact a provider through these controls.

## P5f Personal review decisions
In the isolated public-question workbench only, allow explicit local decisions per verified question: ready for manual entry, skip optional, or return to review. Reject required skips, duplicates, unknown fields and stale revisions or snapshots. Show timestamps and recompute pending required counts. Keep reminders independent. A changed posting or form starts fresh. No answer text, consent, submission or network calls. External caches remain read-only.

## P5g Form comparison
In isolated review mode, compare the current verified posting against its immediately preceding local version. Show unmatched previous and current question wording, group, required status, fields and options, preserving duplicate counts and ignoring question order. Highlight changed notices and incomplete comparisons. Only expose allowed display fields. Missing, invalid or mismatched history gives an unavailable message, never old data or approval. Keep decisions and reminders tied to the current snapshot. No additional provider requests.

## P5h.1 Missing conditions and comparison
Warn on any form version when question or field attributes are withheld. Personal marks do not clear this warning. Compare nested questions within each compliance section without order, preserving duplicates, section membership and option order.

## P5h.2 Resume archived preparation
Record checksums for newly generated local drafts. A reviewer can resume the latest or an explicitly selected archive for the same active preparation and library after reopening the page or server. Verify every file and issue a fresh session ticket. Never trust browser paths or unregistered files. Do not compile on resume.
