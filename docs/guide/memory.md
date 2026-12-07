# Memory

## What this is

Memory keeps short, dated notes, stored exactly as typed, for one repo (every checkout and worktree of it),
for all your repos, for a project crew, or for one crew member. Agents read them back at the start
of a session and search them on demand. It can also import past Claude, Codex, T3, Cursor and pi
sessions as one summary per day, and it carries pi and Cursor sessions into the session memory of
the remember plugin (`remember@claude-plugins-official`), which otherwise covers Claude and Codex only.

Memory is separate from the other places sstack keeps knowledge:

| kind | where | holds |
|---|---|---|
| notes (this page) | `~/.sstack/memory/` | what happened: facts, decisions, in-flight state, word for word |
| lessons | `.sstack/wiki/lessons.md` | corrections that change how agents work (the `reflect` skill) |
| wiki | `.sstack/wiki/` | how the system works ([wiki guide](wiki.md)) |

Memory is off by default. With it off, nothing in sstack behaves differently.

## Before you start

```sh
export PATH="$HOME/sstack/bin:$PATH"
sstack-config sync >/dev/null
```

Run the commands from inside a git checkout. The remember plugin is optional. Without it you get
notes, backfilled history, `show` and `recall`, but no pi/Cursor bridge and nothing goes into remember's files.

## Turn it on

```sh
sstack-memory status  # exit 3
sstack-memory init
sstack-memory status
```

`init` writes `[memory] enabled = true` to the local layer (`--repo` or `--home` to choose another),
and never overwrites an existing `[memory]` table. It then reports whether remember is installed and
usable, and prints a session-start hook snippet for each harness it finds. Paste the Claude snippet
into `~/.claude/settings.json` and the Codex one into `~/.codex/hooks.json`. The pi extension already
has the hook. Cursor drops start-hook context, so on Cursor the `sstack` skill's start step runs
`sstack-memory show` instead. A repo-layer `[memory]` counts only for a trusted repo
(`~/.sstack/repos.txt`). `SSTACK_MEMORY=1` or `0` overrides every layer. The other keys
(`inject_max_kb`, `memory_max_kb`, `backfill_since`, `backfill_remember_days`) are in
[configuration](configuration.md) and [docs/spec/config.md](../spec/config.md).

## Notes and scopes

```sh
SSTACK_MEMORY=1 sstack-memory note "We ship on Fridays; freeze Thursday noon."
SSTACK_MEMORY=1 sstack-memory note "Prefers small PRs" --scope global --as user
printf 'Handoff:\n- migration half done\n' | SSTACK_MEMORY=1 sstack-memory note -
```

Each note gets a header line `### <time> | <author> | n-<id>` and its text unchanged. The command
prints the id. Scopes:

- `project` (default): this repo, shared by its worktrees.
- `global`: every repo on this machine.
- `crew` and `member:<name>`: a project crew. Members use `sstack-crew note`, which picks the scope.

`--replace` starts a scope afresh and archives the old file. When a scope file grows past
`memory_max_kb`, its oldest notes move whole to `<scope>.archive/<date>.md`. Nothing is deleted and no
model runs.

## Show and recall

```sh
SSTACK_MEMORY=1 sstack-memory note "Chose sqlite for the cache"
SSTACK_MEMORY=1 sstack-memory show
SSTACK_MEMORY=1 sstack-memory recall sqlite cache
```

```text
# expect
## sstack memory
…
memory:project:…: Chose sqlite for the cache
```

`show` prints notes newest first (project and global by default, `--scope` to choose), then the last
three days of backfilled history, all within `inject_max_kb` (`--max-kb` overrides). When something
didn't fit, the last line points at `recall`. `recall` matches every term on one line (case-insensitive)
across notes, archives, history, the import ledger, the repo and home wiki, accepted lessons, and
remember's files when the bridge is on. `--source` narrows the search and `--json` prints objects.

## Promote a note to the wiki

When a note turns out to describe how something works, copy it into a wiki page. Without `--yes`
the command only previews. An unknown id, as here, exits 1:

```sh
SSTACK_MEMORY=1 sstack-memory promote n-00000000 --page caching  # exit 1
```

With `--yes` the note is appended under `## From memory` on the page (`--wiki global` for the home
wiki). `--create --summary "<text>"` makes a new page, then the index is rebuilt and linted. If lint
fails, both files are restored. The note itself becomes a one-line pointer to the page. `lessons` and
`index` are refused.

## Session start

| harness | how notes arrive |
|---|---|
| Claude, Codex | the session-start hook snippet from `init`: sstack notes only (remember loads its own files) |
| pi | the sstack extension, once per session: notes plus remember's files |
| Cursor | none: the `sstack` skill runs `sstack-memory show --harness cursor` |

The hook prints nothing when memory is off, on a config error, or for the bridge's own summarizer
session. remember's files are skipped when they are symlinks or tracked by git, as remember itself does.

## The pi and Cursor bridge

```sh
SSTACK_MEMORY=1 sstack-memory status
sstack-memory status --json  # needs: remember plugin and memory on
```

At pi or Cursor session end, `sstack-hook session-end` starts a detached summarizer, so the harness
never waits. It reads only the new part of the transcript, scrubs secrets, dispatches the `scout`
role, and appends one `## HH:MM | <branch>` entry to remember's `today-<date>.md` under remember's
`staging.lock`. It never writes `now.md`. The bridge stays off, and `status` and `sstack-doctor` say
why, unless remember 0.43.x is installed, its entry header matches, and remember has a session record
for this repo. Reasons are logged to `~/.sstack/memory/<repo>/bridge.log`. remember consolidates
staging files at the next Claude or Codex session start.

## Backfill past sessions

```sh
SSTACK_MEMORY=1 sstack-memory backfill --since 30d
```

The default run is a dry run and writes nothing. It prints sessions, messages and days per source, the
files it skipped and why, the scout model, estimated tokens and calls, and where each day will go.
The last `backfill_remember_days` days go to remember's staging when the bridge is on. Older days, and
days remember already consolidated, go to `~/.sstack/memory/<repo>/history/`. Then:

```sh
sstack-memory backfill --since 30d --yes  # needs: memory on and past sessions
sstack-memory backfill --ingest           # needs: the dispatched reports
```

`--yes` writes scrubbed per-day extracts and briefs under `.sstack/runs/memory-backfill-<stamp>/` and
prints one dispatch line per day. An agent runs those lines (the `memory` skill says how), or
`--via headless` runs them in this process. `--ingest` reads each day's report and writes its
summary. A day without a summary is skipped and retried next time. A ledger (`imported.jsonl`)
makes reruns pick up only new messages and makes a second ingest write nothing. Today is never
backfilled: the live bridge covers it. `--source` limits the sources, `--thread` picks one T3
thread, and `--scope member:<name>` sends each day to a crew member's notes. Orca sessions are not
imported yet.

## Crew

With crew and memory both on, `sstack-crew note "<text>"` writes to your member scope; the Captain's
notes, and `sstack-crew note --crew`, go to the shared crew scope. Hire briefs and `sstack-crew captain` include the crew
and member scopes. Hires, losses, fires and disbanding are noted in the crew scope automatically.
On T3, `sstack-crew adopt <name> --thread <id> --harness <h>` turns an existing thread into a member
and backfills that thread into its scope. See the [crew guide](crew.md).

## Limits and privacy

- Notes are stored as typed, secrets included. Don't put secrets in notes.
- Transcripts are scrubbed (common token, key and password-in-URL shapes, `.env`-style lines) before
  any model reads them, and backfill keeps summaries only, each with a pointer to its source.
- remember dates a backdated staging file from its name with a model, so the result can vary.
  Only the last `backfill_remember_days` days go there for that reason.
- The bridge's summarizer is a session inside the repo, kept out of remember by
  `REMEMBER_NESTED_SUMMARIZER=1`. A host that strips environment variables may let one stray save through.
- On pi and Cursor with `[reflect] auto`, each session end runs both reflect and the bridge.
- `recall` is a plain text search, not a semantic one. Memory isn't synced across machines.

## How to change this

The contract is [docs/spec/memory.md](../spec/memory.md); the code is `lib/sstack_memory.py`, with
`bin/sstack-memory`, the `session-start` hook in `bin/sstack-hook` and `defaults/hooks/pi-sstack.ts`.
Tests are `tests/test_memory_*.py` and `tests/test_crew_memory.py`. The skill is
`skills/memory/SKILL.md`, and the gitleaks notice for the scrub rules is in
[THIRD_PARTY.md](../THIRD_PARTY.md).
