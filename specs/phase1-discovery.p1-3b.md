# P1.3b · Windows Task Scheduler · 2026-12-11

- Implemented preview, install, status, and disable for a task scoped to the selected discovery database. The task runs a pinned absolute Python and configuration path as the current interactive user, without a console or a password. The task does not wake the computer. Business hours and coalescing are applied by the P1.3a core.
- Windows acceptance: 85 focused tests passed. Ruff and formatting checks passed.
- On this Windows machine, registered and started an isolated task with spaces and Chinese characters in its configuration path. The scheduled action returned exit code 0 and saved its not-due result to both SQLite and the local tick log. Verified disable and reinstall, then removed the test task.
- The real pilot uses the verified public-board example catalog and writes to its own local database. Task registration and synthetic invocation are accepted. The next business-window collection and seven days of unattended evidence are tracked separately.
