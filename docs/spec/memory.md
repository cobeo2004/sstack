# Memory contract

## Interface and storage

The note, show, recall and promote commands, remember interop (detection, version guard, store resolution, `RememberLock`, `staging_append`) and the `session-start` hook are implemented. Init, the session-end bridge and backfill are planned.

**CLI** `sstack-memory <cmd>`. Exit codes: 0 ok · 1 usage/config (argparse `error()` is overridden to exit 1,
because argparse's default is 2) · 2 an external write failed (lock timeout, rename failed, dispatch failed
on `--via headless`) · 3 memory off (prints one line naming `[memory] enabled`).

| cmd | flags | notes |
|---|---|---|
| `status` | `--json` | on/off, layer, store, bridge state + reason, scopes + sizes, last backfill; off → exit 3 |
| `init` | `--local` (default) \| `--repo` \| `--home` | appends `[memory]\nenabled = true` only if no `[memory]` table exists; checks remember; prints session-start snippets for each harness found (A1); runs while off |
| `note` | `TEXT` (or `-` = stdin), `--scope project\|global\|crew\|member:<name>`, `--replace`, `--as NAME` | verbatim body; refuses (exit 1) a body line that matches the entry-header regex |
| `show` | `--scope S` (repeatable; default project+global), `--harness claude\|codex\|cursor\|pi`, `--max-kb N` | first line `## sstack memory`; newest first; last 3 history days; on pi/cursor `--harness` adds remember files; pointer line when truncated |
| `recall` | `TERMS…`, `--source memory,history,ledger,wiki,lessons,remember`, `--json` | case-insensitive AND of terms per line; every hit `<source>:<path>:<line>: text`; exit 0 even with no hits |
| `promote` | `ID`, `--page NAME`, `--wiki repo\|global` (default repo), `--create --summary TEXT`, `--yes` | without `--yes`: preview, writes nothing; missing page without `--create`: exit 1, nothing written |
| `backfill` | `--since Nd\|Nw\|Nm`, `--source t3,claude,codex,cursor,pi`, `--thread ID`, `--scope member:<n>`, `--yes`, `--ingest [RUN]`, `--via headless` | dry run by default (see S15/S16) |
| `bridge` | (internal; payload JSON on stdin, `--foreground`) | called by `sstack-hook session-end`; documented in the spec only |

**Storage.** `~/.sstack/memory/<repo_key>/{project,crew,member-<name>}.md`, `~/.sstack/memory/global.md`,
`<scope>.archive/<YYYY-MM-DD>.md`, `history/<YYYY-MM-DD>.md`, `imported.jsonl`, `bridge.json` (per-session
transcript offsets), `bridge.log`, `memory.lock`. `repo_key` = `sstack_crew.repo_key` (A2; imported, not copied).
Entry = `### <ISO-8601 local with offset> | <author> | n-<8 hex>` + verbatim body + blank line. The id is
sha256(ts|author|text)[:8]. The author comes from `--as`, else `t3:<id8>` / `orca:<id8>` from the env, else
`$SSTACK_HARNESS`, else `user`. sstack's own header never matches remember's `^## (HH:MM…) \|`, so the two
formats can't be confused.

**Own-file lock.** `memory.lock` + `_flock`, plus a new bounded `_try_flock(f, timeout=10)` loop
(`fcntl.LOCK_NB` / `msvcrt.LK_NBLCK` at `LOCK_BYTE`). Timeout → exit 2. Rewrites use `_atomic_write`, a copy
of crew `write_roster`'s temp+`os.replace` loop with the Windows `PermissionError` retry. On failure the temp
file is unlinked. Ledger appends hold the lock.

**remember lock (`RememberLock`, R9/A4).** It follows the contract in `lib-lock.sh` and copies no code:
- Acquire with `os.mkdir(<store>/tmp/staging.lock)`. Our ownership marker is `owner.sstack.<uuid>` inside the dir.
- POSIX also writes `pid` = `os.getpid()`. Windows writes no `pid` file.
- If the lock is held, poll every 50 ms for up to 10 s. Takeover rules:
  - POSIX, numeric `pid` that `os.kill(pid, 0)` reports dead: steal in place. Rename `pid` →
    `pid.stealing.<ourpid>`, re-read it and compare, write our pid, remove the claim. The directory is never removed.
  - No `pid`, no `pid.stealing.*` and the dir ≥ 30 s old: adopt through the `adopt` marker dir
    (`mkdir adopt`; create `pid` exclusively on POSIX, the owner marker on Windows; `rmdir adopt`).
  - Windows: no liveness check, ever. A numeric `pid` whose dir is ≥ 10 min old → in-place steal without a pid check.
- Release = `rmtree` only when our owner marker (and on POSIX our pid) is present.
- Platform test seam: `_is_windows()`.

`RememberLock(store, name='staging.lock', timeout=10)` is a context manager; a timeout raises `TimeoutError`
(an `OSError`, so the CLI exits 2) and writes nothing. `staging_append(store, day, text)` takes a
`YYYY-MM-DD` day and an entry that starts with `## HH:MM |`; anything else is refused before the lock.
`remember_today()` is the date in `REMEMBER_TZ` when that names a zone, else local.

**Bridge append (A6, recon-2a §2).** Under `staging.lock`: if `today-<d>.md` is non-empty, write `\n`, then the
entry `## HH:MM | <branch>\n<summary>\n`, as a plain append. `<d>` = date in `REMEMBER_TZ`, else local. The
bridge never touches `now.md`, `*.done.md` or remember's cursors. The scout child gets `SSTACK_MEMORY_BRIDGE=1`,
`SSTACK_REFLECT=1` and `REMEMBER_NESTED_SUMMARIZER=1` (remember's documented no-op switch, `pipeline/spawn_guard.py`),
so neither sstack nor remember recurses on the child's session.

**Bridge state** = all of these hold: memory on · remember installed (`~/.claude/plugins/installed_plugins.json`,
`remember@claude-plugins-official`, `user` scope entry else the first, A10) · `plugin.json` version `0.43.*` ·
`python3 -B -m pipeline.entry_header --ere entry` (cwd = installPath, 5 s timeout) exits 0 and its ERE matches
`## 09:05 | b` · a store record exists. The store record is `<primary>/.remember/tmp/session-slug` with
`format=1`, `status=ok` and a `project_dir` that is the primary checkout or one of its worktrees (remember
records the checkout the last session ran in, so a worktree session leaves the worktree path there while its
store stays at the primary's `.remember/`). In external mode (`~/.remember/config.json` present) sstack
scans `~/.remember/*/tmp/session-slug` for the same match. sstack never computes remember's slug. Every "off"
case carries a reason string that `status` and doctor print:

| reason | when |
|---|---|
| `memory off` | `[memory] enabled` is false |
| `remember not installed` | no `remember@claude-plugins-official` entry with an `installPath` |
| `remember <v> is not 0.43.x` / `remember version unknown is not 0.43.x` | `plugin.json` version outside 0.43.x or unreadable |
| `remember entry_header check failed` | the `entry_header` run failed, timed out (5 s) or printed nothing |
| `remember entry header does not match` | its ERE doesn't match `## 09:05 \| b` |
| `no remember session-slug record` (`… (external mode)`) | no record file |
| `remember session-slug record not usable (format=…, status=…)` | this repo's record isn't `format=1`/`status=ok` |
| `remember session-slug record is for another project` | no record's `project_dir` belongs to this repo |

`status` prints `store` and `bridge` (`on`, `version`, `reason`). `recall --source remember` reads the store's
`*.md` files (symlinks skipped) only while the bridge is on.


## Failure modes and limits

| case | behaviour | R |
|---|---|---|
| memory off | status exits 3; hooks do nothing new | R1, R19 |
| remember not installed | notes + history only; doctor suggests installing it | R7, R12, R16 |
| remember version unknown / header mismatch | bridge, loading and backfill-to-remember off; WARN | R8 |
| no session-slug record / project mismatch | bridge off for that repo; WARN | R7 |
| staging.lock held / stale | wait up to 10 s; take over only per R9; else exit 2, nothing written | R9 |
| rename fails mid-write | temp removed, target untouched, exit 2 | R2, R9 |
| harness without a start event | skill start step runs `show` | R5 |
| no transcript (cursor off, pi --no-session) | bridge skips with a logged reason | R6 |
| summarizer dispatch fails | that day stays un-ingested; ledger unchanged; rerun retries | R10, R13 |
| rerun / duplicate backfill | ledger skips; only new messages | R13 |
| backfill of today | refused (today goes through the live bridge) | R12 |
| unreadable / unknown transcript | reported, skipped | R11 |
| secrets in transcripts | scrubbed before the model; summaries only | R14 |
| scope file grows | oldest entries to archive, no model, nothing lost | R3 |
| context budget | notes capped at inject_max_kb with a pointer | R4, R5 |
| remember consolidation needs claude/codex CLI | dry run says so; files wait in staging until it runs | R10 |
| untrusted repo enables memory | ignored; doctor WARN | R1 |
| Windows | stdlib lock with no pid takeover; temp+rename; CI job runs the tests | R9 |
| concurrent notes / bridge writes | lock + atomic rename; tested with parallel processes | R2, R9 |

| promote target page missing / declined | nothing written; note unchanged | R24 |


Orca backfill is skipped, unverified.

## Session-start injection

`sstack-hook session-start --harness <h>` calls `inject(root, harness)` (contract in [hooks.md](hooks.md#session-start)).
It returns `''` when memory is off, when `SSTACK_MEMORY_BRIDGE` is set, or when there is nothing but the header;
otherwise the `show` text. `show --harness pi|cursor` appends remember's files after the notes when the bridge is
on, each as a `### remember <file>` block, in remember's order (`identity.md`, `core-memories.md`,
`today-<remember_today>.md`, `now.md`, `recent.md`, `archive.md`), skipping empty, symlinked and git-tracked
files (one `git ls-files` in the store; if git can't be run, all are skipped). Everything shares one budget;
the first item that doesn't fit and all after it become the pointer line.

## Backfill (planned)

Backfill extracts transcripts, scrubs secrets before dispatch, generates per-day summaries and ingests them with an idempotent source and message marker ledger. Older days and completed staging days go to history; today is never backfilled.

## Failure mode test mapping


| case | test |
|---|---|
| memory off | test_memory_hook::MemoryOff::test_every_harness_silent_when_off; test_memory_notes::Status::test_off_exit_3_one_line |
| remember not installed | test_memory_remember::Detect::test_not_installed_notes_and_history_only; test_memory_doctor::test_remember_absent_suggests |
| version unknown / header mismatch | test_memory_remember::Guard::{test_044_off, test_header_mismatch_off}; test_memory_doctor::test_version_warn |
| no session-slug / project mismatch | test_memory_remember::Store::{test_missing_record_off, test_project_dir_mismatch_off}; test_memory_doctor::test_store_warn |
| staging.lock held / stale | test_memory_remember::Lock::{test_live_holder_exit_2_nothing_written, test_dead_pid_stolen_in_place, test_no_pid_aged_adopted} |
| rename fails mid-write | test_memory_notes::AtomicWrite::test_rename_failure_exit_2 |
| harness without a start event | test_skills::MemorySkillText::test_router_start_step; test_skills harness-note cursor row |
| no transcript | test_memory_hook::Bridge::test_no_transcript_logged |
| summarizer dispatch fails | test_memory_backfill::Ingest::test_failed_day_not_ingested_rerun_retries; Bridge::test_dispatch_failure_writes_nothing |
| rerun / duplicate backfill | test_memory_backfill::Ledger::{test_rerun_skips_imported_picks_new, test_ingest_twice_writes_nothing} |
| backfill of today | test_memory_backfill::Today::test_today_refused |
| unreadable / unknown transcript | test_memory_backfill::Adapters::{test_unreadable_reported_skipped, test_unknown_format_skipped} |
| secrets in transcripts | test_memory_scrub::*; Extract::test_extract_has_no_secret |
| scope file grows | test_memory_notes::Archive::test_oldest_moved_past_cap_nothing_lost |
| context budget | test_memory_recall::Show::test_truncates_with_pointer; SessionStart::test_within_budget |
| consolidation needs claude/codex CLI | DryRun::test_consolidation_cli_line; test_memory_doctor::test_staging_waiting_warn |
| untrusted repo enables memory | test_memory_config::test_untrusted_repo_layer_ignored; test_memory_doctor::test_untrusted_warn |
| Windows | Lock::{test_windows_*}; test_windows (shim); CI windows-latest job |
| concurrent notes / bridge writes | test_memory_concurrency::{test_parallel_notes_all_kept, test_parallel_staging_appends_well_formed} |
| promote target missing / declined | Promote::{test_missing_page_refused, test_preview_without_yes_writes_nothing} |


## Backfill manifest and ledger (planned)

A manifest contains `days`, mapping dates to `report`, `sources` (source, id, marker), and `dest`, plus `scope`. Each successful import records source, id, marker, day, sha256(summary), and dest in the JSONL ledger. Missing reports and reports without a `SUMMARY:` block are skipped without ledger updates. A rerun skips an already imported day, hash and destination. A completed remember staging day goes to history.

## Scrubbing (planned)

Before dispatch, scrub 15 gitleaks rules plus three local rules: .env KEY/TOKEN/SECRET/PASSWORD assignments, URL passwords, and Authorization: Bearer headers. The gitleaks rules are aws-access-token, github-pat, github-fine-grained-pat, github-oauth, gitlab-pat, slack-bot-token, slack-webhook-url, stripe-access-token, private-key, jwt, anthropic-api-key, openai-api-key, gcp-api-key, npm-access-token, and huggingface-access-token. Replace matches with `[REDACTED:<rule>]`. Notes are stored as typed.

## Implemented notes and recall details

A note header is followed by the text as supplied and two newline characters. Lines matching
`^### \S+ \| [^\n]+ \| n-[0-9a-f]{8}$` or `^## \d\d:\d\d \|` are reserved.
`--replace` saves the old content in `replaced-YYYYMMDD-HHMMSS-ffffff.md`. When a scope
exceeds `memory_max_kb`, complete oldest entries are appended to the current date archive; a
single oversized entry remains in the scope. `show` includes history for today and the two
preceding calendar days, based on filenames. Global note, global-only show, and status work
outside a git repository. Repo scopes require a repository.

`recall` searches each selected source line by line with case-insensitive AND terms; JSON results
contain `source`, `path`, `line` and `text`. Promotion searches active and archived notes, previews
without `--yes`, and updates the note only after the wiki page and index pass lint.
