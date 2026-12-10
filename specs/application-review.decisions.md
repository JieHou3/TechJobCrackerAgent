# Application review decisions

1. The fork adds public Greenhouse question preparation as the first Codex application workflow. The existing application executor and isolated résumé evaluator launch Claude. Direct access to the employer's public form schema provides an independently testable review step.
2. Save employer-provided form versions and the applicant's explicit review dispositions independently. This permits auditing corrections without storing personal answers in the job database. Use the existing site guard for requests and keep all writes outside scheduled tools.
3. Use the Windows process creation time for board-import lifecycle checks. The standard board importer must be usable on the same Windows checkout as the review tools. Avoid signals and process-tree control for identity queries.
