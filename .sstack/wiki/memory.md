---
summary: How sstack memory finds remember's store, shares its two locks, guards the bridge, and splits backfilled days
paths: lib/sstack_memory.py, bin/sstack-memory, bin/sstack-hook, defaults/hooks/pi-sstack.ts
updated: c5b2254
---
# Memory

The contract is `docs/spec/memory.md`; this page is the why and the traps.

- Notes live in `~/.sstack/memory/<repo_key>/`, keyed by `sstack_crew.repo_key` (imported, not
  copied), so a crew and its notes always agree on the repo and every worktree shares one store. Crew
  notes and events go through the same `note()` (see [crew-mode](crew-mode.md)).
- Two locks, never nested with each other or with `crew.lock`. `memory.lock` is our own flock with a
  bounded wait (timeout → exit 2), guarding scope files, history, the ledger and `bridge.json`
  offsets. `staging.lock` is remember's mkdir+pid lock, reimplemented from its contract. sstack never
  removes a lock dir it doesn't own, and on Windows never checks a pid: there it takes over only by
  the lock dir's age (30 s without a pid file, 10 min with one). Crew events are queued and written
  only after the crew command's locks are released.
- sstack never computes remember's project slug. The store is wherever remember's own
  `tmp/session-slug` record says it is (`format=1`, `status=ok`, `project_dir` = the primary checkout
  or one of its worktrees). No record means the bridge stays off. Version guard: remember 0.43.x
  only, and its `pipeline.entry_header --ere entry` must match the `## HH:MM | <branch>` header we write.
- The bridge's scout child runs with `SSTACK_MEMORY_BRIDGE=1` (our session-start and session-end hooks
  go quiet), `SSTACK_REFLECT=1` (no reflect handoff) and `REMEMBER_NESTED_SUMMARIZER=1` (remember skips
  the child). Drop one and the summarizer summarizes itself.
- Backfill split: only the last `backfill_remember_days` past days go to remember's staging.
  remember's consolidation model dates a backdated `today-<d>.md` from its filename, which is
  nondeterministic, so older days, and any day that already has `today-<d>.done.md`, go to
  `history/` instead. Ingest re-checks `.done.md`, because one can appear between `--yes` and
  `--ingest`. Today is never backfilled.
- Cursor drops `sessionStart` `additional_context` (forum 158452), so notes reach Cursor only through
  the router's start step (`sstack-memory show --harness cursor`). The hook output is tested, not live.
- The pi/Cursor bridge and `backfill --via headless` dispatch only in repos listed in
  `~/.sstack/repos.txt`: a headless child runs the repo's own `.sstack` harness config.
- Memory and the wiki stay separate: notes say what happened, pages say how things work. `promote`
  copies a note into a page only on `--yes`, then lints and restores both files only on a lint error
  about that page or `index.md`: since `updated` is required, one unstamped page elsewhere would
  otherwise block every promote. Repo pages get `updated` set to HEAD; global pages get none, and a
  global promote ends with the global wiki's auto-commit.
  `recall` reads the wiki through `sstack_wiki.load` (see [wiki-internals](wiki-internals.md)) and
  skips `lessons`, which it reads as accepted lessons instead.
