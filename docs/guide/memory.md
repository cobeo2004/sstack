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
(`~/.sstack/repos.txt`). The local layer is yours only while git ignores it: when
`.sstack/local/config.toml` is tracked (someone committed it), its `[memory]` and `[crew]` tables and
`[decider] url` are ignored like an untrusted repo's and `sstack-doctor` warns. If git can't say whether
it is tracked (git missing, a timeout, a corrupt index), sstack plays safe and ignores them too; doctor
then warns `could not check whether .sstack/local/config.toml is tracked`. `SSTACK_MEMORY=1` or `0` overrides every layer. The other keys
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
session. With memory off, pi still runs the start hook once per session (it prints nothing), and the
router's show step runs `sstack-memory show`, which exits quietly; that is the whole cost. remember's files are skipped when they are symlinks or tracked by git, as remember itself does.

## The pi and Cursor bridge

```sh
SSTACK_MEMORY=1 sstack-memory status
sstack-memory status --json  # needs: remember plugin and memory on
```

At pi or Cursor session end, `sstack-hook session-end` starts a detached summarizer, so the harness
never waits. It runs only in a repo listed in `~/.sstack/repos.txt`, because the dispatch uses the repo's
`.sstack` harness and role settings; elsewhere it logs `skipped: repo not in ~/.sstack/repos.txt`. It reads only the new part of the transcript, scrubs secrets, dispatches the `scout`
role, and appends one `## HH:MM | <branch>` entry to remember's `today-<date>.md` under remember's
`staging.lock`. One run per session at a time: a session end that fires while the last one is still
summarizing logs `skipped: already running` (a claim older than 10 minutes, or whose process died, is
replaced). On Windows sstack can't check whether a process died, so a bridge that crashed blocks
that session's bridge for 10 minutes; its messages wait for that transcript's next session end, and
backfill catches them if none comes. The append happens only if no other run moved the transcript
offset meanwhile, and runs outside sstack's own memory lock, so a slow remember lock never stalls
other memory writes. On Windows, taking over a stale remember lock moves the old lock folder aside
and makes a fresh one, and releasing a lock removes only sstack's own files, so a slow old owner
can't delete its successor's lock. It never writes `now.md`. The bridge stays off, and `status` and `sstack-doctor` say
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
`--via headless` runs them in this process (only in a repo listed in `~/.sstack/repos.txt`). `--ingest` reads each day's report and writes its
summary. A day without a summary is skipped and retried next time. Two ingests at once run one
after the other. Each entry carries an import key (`(import <run id>/<day>/<scope>)`, the run id
being random per `--yes`) in its source line, so an ingest that died after writing but before (or
part-way through) the ledger only writes the missing ledger rows on retry. A ledger
(`imported.jsonl`) makes reruns pick up only new messages and makes a second ingest write nothing.
Ingesting a second run made over the same sessions skips the days whose sessions the ledger already
covers; it keeps progress per scope, so importing a session into the project doesn't hide it from a
member's backfill. If a transcript was rewritten since the last import, the dry run says so and the
whole session counts as new. A project backfill never covers today: the live bridge does. T3 threads
are dated by their last update, so a thread used today is picked up by tomorrow's backfill. `--source` limits the sources, `--thread` picks one T3
thread, and `--scope member:<name>` sends each day to a crew member's notes. Orca sessions are not
imported yet.

## Crew

With crew and memory both on, `sstack-crew note "<text>"` writes to your member scope; the Captain's
notes, and `sstack-crew note --crew`, go to the shared crew scope. Hire briefs and `sstack-crew captain` include the crew
and member scopes. Hires, losses, fires and disbanding are noted in the crew scope automatically.
On T3, `sstack-crew adopt <name> --thread <id> --harness <h>` turns an existing thread into a member
and backfills that thread into its scope, today's messages included (member notes never go to
remember). A memory error during adopt prints a warning; the member is adopted and the exit code is the
delivery's. See the [crew guide](crew.md).

## Limits and privacy

- Notes are stored as typed, secrets included. Don't put secrets in notes.
- Transcripts are scrubbed before any model reads them: common token and key shapes, passwords in
  URLs, `Authorization: Bearer` headers, and `NAME=value`, `export NAME=value` and JSON
  `"name": "value"` forms whose name contains key, token, secret or password (the whole value, quoted
  values with spaces included). YAML `name: value` is redacted only when the value is the last word on
  the line and key, token, secret or password is a word of the name (`api_key: x`, `password: x`), so
  prose such as `Key: the main point is X` or `Monkey: banana` is left alone. A one-word line such as
  `Tokens: 5` is still redacted. Each message is scrubbed on its own, so a secret on its first
  line is caught. Backfill keeps summaries only,
  each with a pointer to its source.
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
