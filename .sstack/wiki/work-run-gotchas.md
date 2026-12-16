---
summary: Traps hit while driving a work run with routed children (protected manifest paths, plan-mode reports, worktree lanes)
paths: skills/work/**, bin/sstack-gate, bin/sstack-dispatch
updated: 1c6fd36
---
# Work run gotchas

- `protected/SHA256SUMS` must list repo-relative paths
  (`.sstack/runs/<run>/acceptance.py`), not paths relative to `protected/`; otherwise the gate
  fails with "protected file is missing".
- Children in plan mode can't write their `--report` file. Save the child's final message (or T3's
  `task_status` JSON) to a file and pass `--report-from <file>` to `sstack-dispatch record`; don't
  re-type it.
- A write child with `isolation: worktree` must be told to edit only its own worktree and to read run
  files by absolute path. "Work ONLY in <parent path>" contradicts the isolation and confuses it.
- Bring a worktree child's diff back with `git apply` of a patch; compare the parent's
  `git status` before and after to catch a child that wrote to the parent.
- Default `implement` skills live on `defaults/steps/implement/step.toml` (with old shipped
  hashes in `RETIRED` at `lib/sstack_configcli.py:19`), not `defaults/roles/implement.toml`:
  the role template is snapshotted by frozen `tests/fixtures/config/*/expected.json` and bare
  `implement` dispatches are tested to leave the brief untouched (`tests/test_skill_resolve.py:98`).
- `lib/sstack_skills.py:find()` skips `OSError` when scanning harness skill dirs because
  `tests/test_doctor.py` `EntryPointerErrorTests` chmods `~/.codex` to `0`, which otherwise
  turns advice-only doctor tests into `FAIL skills resolve` once a default step skill exists.
- Blind review briefs keep intent in `<run>/review/intent.md` (omitting `## Goal`) because
  `sstack-dispatch` appends `## Skills to use` after the brief body.

See [dashboard-file-safety](dashboard-file-safety.md) for what that run's review caught.
