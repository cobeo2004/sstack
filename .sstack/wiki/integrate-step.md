---
summary: Why the integrate step runs in the shared checkout, how its lock and the sync migration work, and the traps behind them
paths: defaults/steps/integrate/**, defaults/roles/integrate.toml, lib/sstack_dispatch.py, lib/sstack_configcli.py, skills/work/steps.md
updated: ee1f0b2
---
# The integrate step

`integrate` sits between `implement` and `gate`. One agent checks the combined work of
several implement children, so each child runs only its narrow tests and the orchestrator
stops re-checking every child. It runs only when 2 or more children landed. With one
child or a local implement, record `done integrate --no-dispatch "single implementer"`.

- **Why `checkout = "shared"`.** Isolation follows `readonly`, not the role. The T3
  adapter and the Claude harness put every write role in a fresh worktree from the last
  commit, which doesn't contain the landed children's uncommitted diffs. A shared role
  drops `write_args` (no `isolation`) and edits the orchestrator's checkout.
- **The lock.** A shared role's holder carries `"shared": true` and blocks every other
  run's writer, whichever one asked first. Plain non-isolated writers (headless, Bash
  children) don't set it: sstack deliberately lets them run alongside another run's
  isolated writer (`tests/test_review_regressions.py` EscalationLockTests).
- **Sync migration.** `sstack-config sync` never overwrites home files. So moving
  `gate` to `after = "integrate"` left old profiles with `gate` and `integrate` as
  siblings, sorted by name: `… gate review pr integrate`. `RETIRED` in
  `lib/sstack_configcli.py` lists the sha256 of each older shipped copy. Sync replaces a
  home file only on a byte match, re-checked just before the copy. Add a hash there
  whenever a shipped `.toml` changes in a way old profiles must pick up (`ades/t3.toml`
  gained `integrate = "implementation"`). Doctor WARNs on any built-in step after `pr`.
- **Custom steps sort first.** A repo step with `after = "implement"` now runs before
  `integrate`, not just before `gate`.
- **The answer key always runs once:** in `integrate`, or before `gate` when integrate
  didn't run (one child, local, disabled, or skipped by `propose`).
