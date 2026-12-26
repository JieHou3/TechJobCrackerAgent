# Application review decisions

1. The fork adds public Greenhouse question preparation as the first Codex application workflow. The existing application executor and isolated résumé evaluator launch Claude. Direct access to the employer's public form schema provides an independently testable review step.
2. Save employer-provided form versions and the applicant's explicit review dispositions independently. This permits auditing corrections without storing personal answers in the job database. Use the existing site guard for requests and keep all writes outside scheduled tools.
3. Use the Windows process creation time for board-import lifecycle checks. The standard board importer must be usable on the same Windows checkout as the review tools. Avoid signals and process-tree control for identity queries.

4. P5b keeps the application cache opt-in and read-only. Discovery can group multiple postings, so use the provider posting ID and current card metadata instead of a grouped job ID or title match. Reuse the attachment verifier to bind each on-demand view to one preparation revision. Keep an independent PDF download for other providers and missing caches.

5. P5b treats conflicting provider identifiers as ambiguous even when one matches. A form can carry additional provider metadata. Project known display fields and flag omitted details so an unrecognized property cannot silently become a displayed answer.

6. P5c keeps follow-up flags separate from provider and applicant dispositions so an unchecked reminder never represents permission. Reuse the attachment gate. Keep history in the workbench only, and reset the visible list when its evidence changes.

7. The workbench has no dependency on an applicant database in interactive public-question mode. Reuse the approved Greenhouse reader, local network guard and form schema. Keep refresh separate from the offline check to prevent accidental repeat traffic.

8. Build the joint review inside the write transaction to avoid replacing a usable version on a failed refresh. Live identity checks accept omitted metadata for legacy replies. Reuse the marked workspace boundary.

9. Render the current verified snapshot locally for fast triage. Filters are mutually exclusive. Edits still revalidate the attachment and revision server-side.

10. Keep personal decisions separate from provider history and keyed to the same immutable snapshot as reminders. This preserves reminders during local corrections and avoids changing the external cache contract. Use the existing joint check and a serialized transaction.

11. Compare visible questions as multisets instead of inferring identity by row number. A reworded question appears on each side. Comparison is display-only and outside the snapshot fingerprint so existing decisions survive an upgrade.

12. Keep display warnings outside the existing snapshot fingerprint. Normalize only the comparison copy of nested compliance questions to avoid spurious notice changes.

13. Keep trusted output hashes outside draft folders, in private workbench state. Scope the index to posting, version, preparation and library. Preserve legacy files for manual inspection without promoting them.
