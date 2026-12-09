# Memory contract

## Interface and storage

The note, show, recall, promote and init commands, remember interop (detection, version guard, store resolution, `RememberLock`, `staging_append`), the `session-start` hook, the pi/Cursor session-end bridge, the secret scrub, the backfill source adapters and the backfill command (dry run, `--yes`, `--via headless`, `--ingest`) are implemented. Crew integration (`sstack-crew note`, memory in briefs, automatic crew events, `adopt`; R20–R22) is specified in [crew.md](crew.md).

**CLI** `sstack-memory <cmd>`. Exit codes: 0 ok · 1 usage/config (argparse `error()` is overridden to exit 1,
because argparse's default is 2) · 2 an external write failed (lock timeout, rename failed, dispatch failed
on `--via headless`) · 3 memory off (prints one line naming `[memory] enabled`).

| cmd | flags | notes |
|---|---|---|
| `status` | `--json` | on/off, layer, store, bridge state + reason, scopes + sizes, last backfill; off → exit 3 |
| `init` | `--local` (default) \| `--repo` \| `--home` | appends `[memory]\nenabled = true` only if no `[memory]` table exists; checks remember; prints session-start snippets for each harness found; runs while off |
| `note` | `TEXT` (or `-` = stdin), `--scope project\|global\|crew\|member:<name>`, `--replace`, `--as NAME` | verbatim body; refuses (exit 1) a body line that matches the entry-header regex |
| `show` | `--scope S` (repeatable; default project+global), `--harness claude\|codex\|cursor\|pi`, `--max-kb N` | first line `## sstack memory`; newest first; last 3 history days; on pi/cursor `--harness` adds remember files; pointer line when truncated |
| `recall` | `TERMS…`, `--source memory,history,ledger,wiki,lessons,remember`, `--json` | case-insensitive AND of terms per line; every hit `<source>:<path>:<line>: text`; exit 0 even with no hits |
| `promote` | `ID`, `--page NAME`, `--wiki repo\|global` (default repo), `--create --summary TEXT`, `--yes` | without `--yes`: preview, writes nothing; missing page without `--create`: exit 1, nothing written; global: no `updated`, the wiki repo is auto-committed |
| `backfill` | `--since Nd\|Nw\|Nm`, `--source t3,claude,codex,cursor,pi`, `--thread ID`, `--scope member:<n>`, `--yes`, `--ingest [RUN]`, `--via headless` | dry run by default (see Backfill command) |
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
  - After a POSIX steal or adopt, unlink any other `owner.sstack.*` marker in the dir (its owner is dead), so
    our release's `rmdir` succeeds instead of leaving the dir for the next writer to adopt after 30 s.
  - Windows: no liveness check, ever. A numeric `pid` whose dir is ≥ 10 min old → steal without a pid check.
  - Windows takeover (adopt or steal), once the `adopt` dir or the `pid.stealing.<pid>` claim is ours:
    rename the whole stale dir to `staging.lock.stale.<12 hex>`, `mkdir` a fresh lock dir, write our marker,
    `rmtree` the stale dir (it was renamed away by us, so it is ours to delete). The stale owner's marker
    never sits in our dir, so its late `release()` finds nothing of its own and leaves our lock alone. If
    someone else makes the fresh dir first, they own it.
- Release never deletes the dir's contents wholesale: unlink our owner marker (already gone → a successor
  replaced the dir: stop), on POSIX unlink `pid` when it holds our pid, then `os.rmdir` the dir, which fails
  harmlessly when a successor's or remember's files are inside. A fresh dir that vanished before our marker
  went in (a stale owner's `rmdir` of it while empty) → poll again.
- Platform test seam: `_is_windows()`.

`RememberLock(store, name='staging.lock', timeout=10)` is a context manager; a timeout raises `TimeoutError`
(an `OSError`, so the CLI exits 2) and writes nothing. `staging_append(store, day, text)` takes a
`YYYY-MM-DD` day and an entry that starts with `## HH:MM |`; anything else is refused before the lock.
Inside the lock, right before the append, it re-checks `today-<d>.done.md`: when remember has retired the day
it raises `DayConsolidated` and writes nothing (the staging file never comes back).
`remember_today()` is the date in `REMEMBER_TZ` when that names a zone, else local.

**Bridge append.** Under `staging.lock`: if `today-<d>.md` is non-empty, write `\n`, then the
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
| a git-tracked `.sstack/local/config.toml` enables memory or crew, or sets `[decider] url` | its `[memory]`/`[crew]` and `[decider] url` ignored like an untrusted repo layer; doctor WARN. git can't tell (missing, timeout, corrupt index) → treated as tracked, doctor WARNs `could not check whether .sstack/local/config.toml is tracked` | R1 |
| a git-tracked `.sstack/local/crew/members/captain.md` in a repo not in repos.txt | ignored as if absent (also when git can't tell); doctor WARN | R1 |
| two bridge runs for one session | the second exits 0 with `skipped: already running` | R6 |
| two `--ingest` runs at once / a crash between write and ledger | the ingest lock serializes them; the import key stops a second append; a retry writes only the missing ledger rows | R13 |
| two backfill runs over the same sessions both ingested | the second finds its sessions already covered by the ledger and is skipped | R13 |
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

## Init

`sstack-memory init [--local|--repo|--home]` (default `--local`; `--local`/`--repo` need a git repo, else
exit 1) runs while memory is off. It reads that layer's `config.toml`: when it has a `[memory]` table it
prints `<path>: [memory] already set; left unchanged` and writes nothing; otherwise it appends
`[memory]\nenabled = true\n` (after one blank line when the file has content) with `_atomic_write` and prints
`<path>: wrote [memory] enabled = true`. `--repo` on an untrusted repo adds a note that the repo layer
counts only for repos in `repos.txt`. Then:

- `remember: not installed; install the remember plugin (remember@claude-plugins-official) for session
  memory on Claude/Codex`, or `remember: <version> at <path>` and `bridge: on (store <path>)` /
  `bridge: off (<reason>)`;
- `session-start hooks:` and one `SNIPPETS` entry per harness found (a `~/.claude`, `~/.codex`, `~/.pi`
  or `~/.cursor` dir, or `claude`/`codex`/`pi`/`cursor-agent` on `PATH`), or
  `session-start hooks: no harness found`. claude: the `SessionStart` JSON for `~/.claude/settings.json`;
  codex: the same for `~/.codex/hooks.json`; pi: already in the extension; cursor: not wired, the sstack
  start step runs `sstack-memory show --harness cursor`.

`bin/sstack-install` prints none of these. Running `init` twice is safe.

## Session-end bridge

`sstack-hook session-end --harness pi|cursor` calls `bridge_spawn(n)` after the reflect handoff. The
checks run in the hook process: harness pi/cursor, `SSTACK_MEMORY_BRIDGE` unset, a git repo, memory on (a
bad config counts as off), and the repo listed in `~/.sstack/repos.txt` (the dispatch would otherwise run the
repo's own `.sstack` harness argv and roles, unasked). While off it does nothing at all. With memory on, an
untrusted repo, the bridge off or no transcript file is logged (`skipped: repo not in ~/.sstack/repos.txt …`,
`skipped: bridge off (<reason>)`, `skipped: no transcript`) to stderr and to
`<memory>/<repo_key>/bridge.log`, and the hook returns. Otherwise it starts
`[python, bin/sstack-memory, bridge, --foreground]` detached (`NEW_GROUP`, stdout/stderr discarded) with
`{harness, cwd, transcript, session_id}` on stdin, and returns without waiting.

The foreground run (`bridge_run`) repeats the checks, then:

0. Claims the session: an `O_EXCL` file `<memory>/<repo_key>/bridge-claims/<sha256(transcript path)[:16]>.claim`
   holding `<pid> <token>`, made only under `memory.lock` and held for the whole run. A claim is stale after
   10 min, or on POSIX as soon as its pid is dead (Windows: age only, no pid probe); a stale claim is replaced.
   A live claim → log `skipped: already running`, return 0. The run removes its own claim (by token) at the end.
   So on Windows a bridge that crashed holds its session for up to 10 minutes: a session end in that window
   is skipped, its messages stay behind the unchanged offset until that transcript's next session end, and
   backfill is the safety net.
1. Reads this transcript's offset (a line number) from `bridge.json` under `memory.lock`. pi's
   `session_shutdown` fires again on new/resume/fork, so each run sees only messages on later lines.
   An offset past the file's last message (a replaced file) reads it whole.
2. Extracts user/assistant text with the harness's adapter (below), keeps messages after the offset and
   scrubs each message body before it gets its `<role>: ` prefix. Nothing new → logs `skipped: nothing new`,
   writes nothing.
3. Writes `<root>/.sstack/runs/memory/<YYYYMMDD-HHMMSS>/` with `transcript.txt`, `brief.md` and the
   `report.md` path.
4. Calls `sstack_dispatch.main(["scout", "--brief", …, "--report", …, "--title", "sstack memory bridge",
   "--via", "headless"])` from the repo root with `SSTACK_MEMORY_BRIDGE=1`, `SSTACK_REFLECT=1` and
   `REMEMBER_NESTED_SUMMARIZER=1` set (and restored after).
5. Takes the text after the report's first `SUMMARY:` (a scout panel: its first `exit 0` member), drops
   lines that start with `#` or match either entry-header regex, and scrubs it. A non-zero exit, a
   crash, no report or no summary → logged, offset kept, nothing written, return 2.
6. Under `memory.lock`: re-reads the offset; if it changed since step 1 (another run appended), logs
   `skipped: offset moved while summarizing` and returns 0 without appending. Then, outside `memory.lock`
   (the claim already serializes runs for the session, and `staging_append` may wait up to 10 s on
   remember's `staging.lock`, which must not stall every repo's memory writes),
   `staging_append(store, remember_today(), "## HH:MM | <branch>\n<summary>")` (time in `REMEMBER_TZ`,
   else local; branch from `git symbolic-ref --short HEAD`, else the short commit, else `HEAD`). A lock
   timeout or write error → logged, offset kept, return 2. Then under `memory.lock` again: if the offset is
   still the step-1 value, save the new one (the last summarized line); else log `offset moved after the
   append` and leave it. A lock timeout here → logged (the messages may be bridged again), return 2.
7. Logs `appended <n> messages to today-<d>.md`, returns 0.

The bridge never touches `now.md`, `*.done.md` or remember's cursors.

## Scrubbing

`scrub(text) -> (text, {rule: count})` runs before any model sees an extract (bridge and backfill), and
again over the bridge summary and every ingested summary. Extracts are scrubbed one message body at a time,
before the `<role>: ` prefix goes on, so a secret on a message's first line still starts a line.
Each match becomes `[REDACTED:<rule>]`; for a rule with a capture group only the secret group is replaced,
so `API_KEY=` and surrounding words stay. Rules, in order:
private-key, jwt, aws-access-token, github-pat, github-fine-grained-pat, github-oauth, gitlab-pat,
slack-bot-token, slack-webhook-url, stripe-access-token, anthropic-api-key, openai-api-key, gcp-api-key,
npm-access-token, huggingface-access-token (gitleaks, MIT, translated from RE2: a leading `(?i)` becomes
a scoped `(?i:…)`, every rule runs with `re.ASCII`; notice in [THIRD_PARTY.md](../THIRD_PARTY.md)), then
sstack's own:
- `env-secret`, three forms. NAME is one identifier token of at most 128 characters
  (`[A-Za-z_][A-Za-z0-9_.-]*`). A `"…"` or `'…'` value is always replaced whole, to its closing quote
  (spaces included; an unclosed quote runs to the end of the line).
  - `[export ]NAME=value` at a line start, NAME containing KEY, TOKEN, SECRET or PASSWORD/PASSWD in any
    case: an unquoted value is the whole run of non-space characters (`A_SECRET=a,b` and `A_SECRET=,x`
    are redacted whole, and so is a value an earlier rule only partly redacted).
  - `"NAME": value` (JSON) anywhere, same NAME test: an unquoted value also stops at `,` `]` `}`.
  - `[- ]NAME: value` (YAML) at a line start, only when the value is the last token on the line (a
    ` # comment` may follow; a `\r` before the line end counts as the end) and KEY, TOKEN, SECRET or PASSWORD/PASSWD (plural or trailing digits allowed) is
    a whole word of NAME: it starts NAME, follows `_` `-` `.`, or starts a camelCase word. So
    `password: hunter2`, `api_key: sk-x`, `GITHUB_TOKEN: x` and `apiKey: x` are redacted, while
    `Monkey: banana`, `Keyboard: mechanical` and `Key: the main point is X` stay. A one-word value after
    such a word (`Tokens: 5`) is still redacted.
  The name test runs in Python on the matched token, so the pattern has no nested repetition and stays
  linear on any input (300 KB of adversarial text scrubs in well under 1 s).
- `url-password` (`://user:<pw>@`).
- `bearer-token`: `Authorization: Bearer <token>`, also quoted (`"Authorization": "Bearer <token>"`) or with
  `=`, case-insensitive.

Notes are stored as typed; the scrub never touches them.

## Backfill adapters

`sessions(root, sources, since=None, thread=None) -> ([Session], [(path, reason)])`. A `Session` is
`(source, id, cwd, day, messages[(role, text)], marker, full[(role, text, day)])`, user and assistant text
only; `day` is the local date of its last kept message; `messages` are those on or after `since`, `full` all
of them. `marker` is `<count>:<sha256 of the first count messages of full>[:16]` (`message_marker`), over the
whole transcript so a later, shorter `--since` still matches it. `since` (ISO date) drops older messages and
skips files whose mtime is older. `thread` keeps one session id.
A file that can't be read or decoded → `unreadable: <error>`; a file with no JSON object, the wrong
header or a non-`.jsonl` name → `unknown format`; a field of an unexpected type (a list where a string or
object belongs) → `malformed: <error>`, or for T3 `unknown format`. Adapters type-check every field they
read; a bad entry inside a good file is dropped. All go to the skipped list; none is fatal.

| source | files | belongs to the repo when | dated by | kept |
|---|---|---|---|---|
| claude | `~/.claude/projects/*/*.jsonl` | a line's `cwd` has the same primary checkout (worktrees included) | each line's `timestamp` | `type` user/assistant, not `isMeta`; text blocks only (no tool use/results) |
| codex | `~/.codex/sessions/**/rollout-*.jsonl` | `session_meta.payload.cwd` matches | line `timestamp` | `response_item` messages with role user/assistant (never developer), minus injected `<environment_context>`/`<user_instructions>` |
| t3 | `t3 thread list --project <primary> --json`, then `t3 thread show <id> --messages 100000 --json` (`T3CODE_CLI_PATH`, else `t3` on `PATH`, else `~/.t3/bin/t3`) | listed for the project | `updatedAt` | `messages[]` role user/assistant; no CLI → skipped `t3 CLI not found` |
| cursor | `~/.cursor/projects/<slug>/agent-transcripts/**` for the primary checkout and each worktree, slug = path with every run of non-alphanumerics → `-` | its folder's slug | file mtime | `role` user/assistant, text blocks |
| pi | `~/.pi/agent/sessions/*/*.jsonl` (v3) | the `session` header's `cwd` matches | entry `timestamp` (else `message.timestamp` ms) | the active branch only (from the last entry back through `parentId`), role user/assistant |

A cwd that no longer exists matches when git still lists it as a worktree or it lies inside the primary
checkout. `transcript_messages(harness, path)` gives one file's `[(line, role, text, day)]` for the bridge.
Orca backfill is skipped, unverified.

## Backfill command

`sstack-memory backfill` reads past sessions through the adapters above, keeps only what the ledger has not
imported, and groups them by day (a session belongs to its `day`). A project backfill never touches today:
sessions whose day is today or later are left out (today goes through the live bridge and remember's own
hooks), and a `--since` that covers only today (`--since 0d`) exits 1 with `today goes through the live
bridge`. T3 threads are dated by `updatedAt`, so a thread touched today is picked up by tomorrow's project
backfill. A member-scope backfill (`--scope member:<name>`, used by `adopt`) includes today: it writes
member notes, never remember, and the thread `adopt` just messaged always counts as today.

- `--since Nd|Nw|Nm` (default `[memory] backfill_since`): the first day kept is today − N days (w = 7, m = 30).
- `--source a,b` (default all five), `--thread ID` (one session id), `--scope member:<name>` (summaries become
  notes in that member's scope, author `backfill`, one note per day; used by crew `adopt`).
- Ledger filter: progress is kept per `(source, id, scope)`, scope `project` (remember or history) or
  `member:<name>`, so a project import never hides a session from a member backfill and the reverse. The
  newest matching row's marker `<count>:<hash>` is trusted when the hash of the session's first `count`
  messages still matches: only `full[count:]` (and on or after `since`) is new. When it does not match (the
  transcript was rewritten or is shorter) every message counts as new, and the dry run prints
  `<source> <id>: transcript changed since the last import; all its messages count as new`. A session with
  nothing new is left out.
- Destination per day: `member:<name>` when `--scope` is given; else `remember` when the bridge is on, the day
  is one of the last `backfill_remember_days` past days and the store has no `today-<d>.done.md`; else `history`.

**Dry run** (the default) writes nothing and prints, in order:
1. `backfill dry run: <since> .. <yesterday> (today excluded: today goes through the live bridge)`, or with
   `--scope`, `backfill dry run: <since> .. <today> (today included: member:<name> never goes to remember)`
2. one line per requested source: `<source>: <n> sessions, <n> messages, <n> days`, then one
   `transcript changed` line per rewritten session
3. one `skipped: <path>: <reason>` line per skipped file
4. `scout model: <harness>/<model> (<route>)`, `scout model: panel <a>, <b>` or `scout model: local`
5. `estimate: ~<chars/4> input tokens, <days> scout calls (estimate)`
6. one line per day: `<d>: <sessions> sessions, <messages> messages → <dest>`
7. `consolidation needs a Claude/Codex session start (claude CLI: found|missing, codex CLI: found|missing)`
8. `dry run: nothing written; add --yes to write the extracts and briefs` (or `nothing new to import`)

**`--yes`** writes `<root>/.sstack/runs/memory-backfill-<YYYYmmdd-HHMMSS>[-n]/`: per day `day-<d>/extract.md`
(the new messages as `<role>: <text>` under `## <source> <id>`, scrubbed) and `day-<d>/brief.md`, plus
`manifest.json`. It then prints one line per day,
`sstack-dispatch scout --brief <brief> --report <day-<d>/report.md> --title "sstack memory backfill <d>"`, and
`then: sstack-memory backfill --ingest <run>`. With `--via headless` (needs `--yes`, and the repo in `~/.sstack/repos.txt`: else exit 1
`--via headless refused: …`) sstack runs those
dispatches itself, at most `rules.max_parallel` at a time, from the repo root with the bridge's guard env
(`SSTACK_MEMORY_BRIDGE`, `SSTACK_REFLECT`, `REMEMBER_NESTED_SUMMARIZER` = 1); each day's dispatch output goes
to `day-<d>/dispatch.log`. Any failed dispatch → exit 2 (the other days' reports stay).

**`--ingest [RUN]`** (a run dir name or path; default the newest `memory-backfill-*`) holds sstack's own
per-repo ingest lock (`<memory>/<repo_key>/ingest.lock`, an flock) for the whole run, so parallel ingests run
one after another; one that waits more than 300 s exits 2 (`another backfill --ingest is still running`).
Every entry carries an import key, `<run id>/<d>/<scope>` (scope `project` or `member:<name>`), in its
source line. The run id is a random uuid4 hex `backfill --yes` writes to the manifest, so two worktrees
sharing the store never collide on a run dir name; a manifest from before it falls back to
`<repo_key>/<run dir name>`. It handles each manifest day in date order:
- no report, or a report without a `SUMMARY:` block (a panel report uses its first exit-0 member's report)
  → `<d>: skipped (<reason>)`, ledger unchanged, so a later `--ingest` retries it;
- idempotence is per source row. The entry's rows are the ledger rows with its import key (a row without a
  key: the same day, summary sha256 and destination). A source with no such row is still missing, unless the
  ledger's latest marker for (source, id, scope) already covers its manifest marker: it is the same marker,
  or it moved on from the `base` marker the plan started from (another run imported since) and counts at
  least as many messages. A ledger still at `base` covers nothing, so a rewritten transcript is imported
  again. A manifest without `base` (written before it existed) compares counts only. A manifest without
  `run_id` also matches entries under its old key, `<run dir name>/<day>/<scope>`. Rows
  present and nothing missing → `<d>: already imported`; no rows and every source covered →
  `<d>: already imported (its sessions are in the ledger)`, nothing written;
- the entry text is `<summary>\n→ source <source>:<id>, <source>:<id>… (import <key>)`;
- when the entry has some ledger rows, or a destination already holds `(import <key>)` (history, the member
  scope and its archive, the store's `today-<d>.md` / `.done.md`), a run died between the write and the
  ledger (or part-way through its rows): only the missing ledger rows are written, never the summary again,
  and the line reads `<d>: <dest> (was written; ledger completed)`;
- `remember`: re-checked first; a bridge that is now off, a day that is now today or later, or a
  `today-<d>.done.md` that appeared since → `history` instead. Otherwise `staging_append(store, d,
  "## 12:00 | <branch>\n<text>")` under `staging.lock`; a `.done.md` that appears while it waits for the lock
  (`DayConsolidated`) → `history` instead;
- `history`: the text plus a blank line appended to `history/<d>.md` with `_atomic_write` under the memory lock;
- `member:<name>`: one note with the same text, author `backfill`;
- each written day appends one ledger row per missing source session. A write failure (lock timeout, rename) →
  that day is reported, the rest go on, exit 2.

The summary is the `SUMMARY:` text with header-like lines dropped and scrubbed again (`report_summary`).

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
| tracked local layer enables memory/crew | test_memory_doctor::Doctor::{test_tracked_local_layer_ignored, test_tracked_local_crew_ignored}; ReviewRound2::{test_undecidable_tracked_check_fails_closed, test_tracked_local_decider_url_dropped, test_tracked_local_captain_ignored_untrusted} |
| two bridge runs for one session | test_memory_hook::Bridge::{test_overlapping_run_skipped, test_offset_moved_during_dispatch_no_append, test_stale_claim_taken_over, test_staging_append_outside_memory_lock} |
| parallel ingests / crash between write and ledger | test_memory_backfill::ReviewRound1::{test_parallel_ingests_append_once, test_ledger_crash_retry_writes_once, test_ingest_lock_held_exit_2}; ReviewRound2::{test_partial_ledger_retry_completes_missing_rows, test_import_key_uses_manifest_run_id, test_second_run_over_same_sessions_skipped} |
| Windows | Lock::{test_windows_*} (incl. test_windows_adopted_lock_survives_stale_release, test_windows_release_race_keeps_successor); test_windows (shim); CI windows-latest job |
| concurrent notes / bridge writes | test_memory_concurrency::{test_parallel_notes_all_kept, test_parallel_staging_appends_well_formed} |
| promote target missing / declined | Promote::{test_missing_page_refused, test_preview_without_yes_writes_nothing} |


## Backfill manifest and ledger

`manifest.json`: `{"days": {"<d>": {"report": "day-<d>/report.md", "sources": [{"source", "id", "marker"}],
"dest": "remember|history|member:<name>"}}, "scope": "member:<name>" | null, "since": "<d>", "run_id": "<32 hex>"}`; a relative
`report` is relative to the run dir.

`imported.jsonl` (one JSON object per line, appended under the memory lock): `{"source", "id", "marker",
"day", "sha256", "dest", "scope", "key"}`, where `sha256` is the hex digest of the summary, `dest` is where it
actually went, `scope` is `project` or `member:<name>` (the progress key with source and id; a row without it
counts as `member:<name>` when `dest` is one, else `project`) and `key` is the import key. `status` reports `last_backfill` as the ledger's modification time.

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
