# P1.4b · Current-version tagging · 2026-12-11

- The existing tagging tools and skills can consume complete versions from the incremental discovery queue. The tagger can read the current JD without replacing the saved historical text. Tag submission checks the current version and daily budget atomically before saving a new JD and its tags together.
- Synthetic tests confirmed same-version replay without double charging, rejection of a changed version, continued visibility of historical tags on already shown jobs, no repeat after unchanged discovery, deferred classification when details are incomplete, and rejection when a concurrent worker uses the last daily slot.
- Historical review cases are counted for user review. This slice does not revise past user labels or run a background model. Real use requires the tagger and scheduler to point to the same database; the Windows pilot has an isolated database.
- The selected Windows suite exposed an existing test that reads a UTF-8 exported apply list using the system GBK encoding. The same failure was reproduced on the preceding version.
- Windows verification: 156 focused tests passed with Python UTF-8 mode, including the existing synthetic journey across all four skills. Ruff and formatting checks passed.
