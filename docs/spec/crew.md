# Crew mode — contract


**Command** `sstack-crew <sub>` (argparse subparsers; every sub takes `--json` where it prints data).

| sub | flags | does |
|---|---|---|
| `status` | `--json` | lines `crew: on|off`, `layer: <where enabled came from>`, `start: manual|auto`, `ade: <name>|none`, `you: captain|<member>|none`, `members: <n> live, <m> lost`. Reads the roster only, no ADE call |
| `init` | `--local` (default) `| --repo | --home` | writes `[crew]\nenabled = true\nstart = "manual"` into that layer's `config.toml` if the file has no `[crew]` table (else `keep`), copies `captain.md` and `example.md.sample` into `~/.sstack/crew/members/` if missing, checks ADE, Orca orchestration probe, `.sstack/local/` ignored (`git check-ignore`), prints `next: /crew`. Never overwrites. Works with crew off |
| `captain` | `--takeover` | registers this thread (T3 `T3CODE_THREAD_ID` / Orca `ORCA_AGENT_SESSION_ID`) as roster `captain` (depth 0). A different live captain → exit 1 unless `--takeover` (restart, R9). Resolves `captain.md` from home, trusted repo, then local, records its path and prints its body, the ADE crew note, roster and last 20 log lines |
| `hire <name>` | `--file <path>` `--to home|repo` (default home) `--as <me>` `--task <text>` | resolves member file, validates, checks `can_hire` of caller, depth/live caps, starts thread/worker with a composed brief, writes roster entry |
| `send <to> <text|->` | `--as <me>` | `<to>` = member name or `@all`; logs `pending`, delivers, logs `delivered|failed` |
| `resend <id>` | `--as <me>` `--force` | re-delivers a failed message or a pending message at least 60 seconds old; `--force` overrides the wait |
| `roster` | `--json` | checks each member through the ADE, including the Captain unless it is the current thread or has an Orca session address (whose liveness is unknown), marks unreachable `lost`, prints table |
| `fire <name>` | `--as <me>` | stops member + its hires (children first), drops them from roster |
| `disband` | `--as <me>` (captain only) | fires everyone, deletes `roster.json`, keeps the log |
| `note <text|->` | `--as <me>` `--crew` | `sstack-memory note` into `member:<me>`, or the `crew` scope for the Captain or with `--crew`, author `<me>`; prints the note id. Memory off → exit 3 with memory's one line (`memory off: set [memory] enabled = true`); a memory lock timeout or failed rename → exit 2 |
| `adopt <name>` | `--thread <id>` `--harness <h>` (both required) `--as <me>` `--via headless` | T3 only (another ADE → exit 5 `adopt supports T3 only`). Under the lock, runs hire's checks (name, reserved `captain`, caller live and `can_hire`, caps → exit 6, live clash, parent cycle) and refuses a thread already on the roster; writes a `live` member with `id` = `address` = the thread id, and a `~/.sstack/crew/members/<name>.md` stub (`harness: <h>`) when no member file resolves. After the lock: sends the identity message (as `send`), then runs `sstack-memory backfill --source t3 --thread <id> --scope member:<name> --yes` (plus `--via headless`), which prints the dispatch line; the member-scope backfill includes today's messages. Any memory error (a
crash included) prints `sstack-crew: memory: backfill failed (…); the member is adopted` and never changes the
exit code. Memory off → no backfill, one line says how to run it later. Exit = the delivery's |

Caller identity: `--as` wins; else match `T3CODE_THREAD_ID` / `ORCA_AGENT_SESSION_ID` against roster
ids; else exit 1 `who are you? pass --as <name>`.

**Exit codes**: 0 ok · 1 usage / config / member-file / identity error · 2 ADE call failed
(delivery `failed`, hire/stop failed) · 3 crew off (one line, R2/R29) · 4 tool payload on stdout
(T3 `fire`/`disband` only; nothing else uses 4) · 5 no ADE or ADE without crew capability (R3) ·
6 cap refused (depth, live, pair) and escalated to the Captain · 7 target `lost`, not on roster, or broadcast has no live recipient.

**Off gate** (R2, R29): with crew off, `status` exits 3 printing exactly one line:
`sstack-crew: crew is off; set [crew] enabled = true (or SSTACK_CREW=1), see docs/guide/crew.md`
plus `; <n> live members: roster, fire and disband still work` when the roster has live members.
`init`, `roster`, `fire`, `disband` run while off; `captain`, `hire`, `send`, `resend`, `note`, `adopt` exit 3.

**State** `~/.sstack/crew/<key>/` (`<key>` = `<sanitized primary dir name>-<sha256(str(primary.resolve()), casefolded on Windows)[:8]>`;
the `-hash` suffix means a key never equals `members`): `roster.json`, `log.jsonl`, `log.jsonl.1`,
`log.jsonl.2`, `crew.lock`, `briefs/<name>.md`, `hook/` (`SSTACK_HOOK_STATE` for crew caps).
Outside git → exit 1 `crew needs a git repo`.

**Memory** (R20–R22, only with `[memory]` on; [memory.md](memory.md)): crew notes live under
`~/.sstack/memory/<key>/` (same `<key>`): `crew.md` and `member-<name>.md`. A hire or re-hire brief
gets the `crew` and `member:<name>` scopes as `sstack-memory show` prints them (within
`inject_max_kb`) before the log tail, plus one line telling the member to note decisions and
handoffs with `sstack-crew note "…" --as <name>` before ending a turn; `captain` prints the `crew` and
`member:captain` scopes after the crew note. Automatic events are crew-scope notes by `crew`, written
after every crew lock is released: `hired <name> (parent <p>)` (hire and adopt), `lost <name>`
(roster check or an expired reservation), `fired <name>`, `disbanded`. Memory off → none of this;
briefs are byte-identical to the memory-less ones. A memory error is printed to stderr and never
changes a crew exit code.

**roster.json** `{"version":1,"repo":key,"path":"<primary>","members":{name:{"id","address","ade",
"parent","depth","status":"hiring|live|lost","file","hired"}}}`; captain is the member named `captain`.
A hire reserves its name and capacity as `hiring` under the lock, launches outside it, then finalizes or removes the reservation. A reservation expires 30 seconds after the 60-second launch timeout. Fire refuses a subtree with an active reservation, and a hire whose caller sits under a member still being hired is refused until that launch completes (so a failed re-parent cannot leave a new member past `max_depth`). Orca fire and disband hold the lock while stopping workers. Written only under `crew.lock` with tmp + `os.replace` (retry `PermissionError` 5× 50 ms on Windows). A corrupt roster produces an error naming the file and a doctor FAIL.

**log.jsonl** append-only events, folded by readers: `{"event":"message","id":"m-<8hex>","ts","from",
"to","text","group":<id|null>,"kind":"msg|escalation"}` and `{"event":"status","id","ts",
"status":"pending|delivered|failed","error":<str|null>}`. A message's state = its last status event.
`@all` = one message event per live recipient (sender excluded), same `group`. Pair cap: message
events either direction between the same two members with `ts` in the last 10 min ≥
`max_pair_messages` → refuse (exit 6), escalation message `crew → captain` (kind `escalation`, not
counted). Check + append happen under one `crew.lock` hold; delivery happens outside the lock.
Rotation under the lock before an append when size ≥ `log_max_mb` MiB: drop `.2`, `.1→.2`,
`log→.1` (3 files kept). `resend` of an id not in any of the 3 files → exit 1 `rotated out`.

**Member file** `<name>.md`: layers `~/.sstack/crew/members/` then `<repo>/.sstack/crew/members/`
(this checkout's, else the primary's); trusted repo wins, untrusted repo files are ignored and doctor warns with their paths. `hire --file` refuses when a higher layer would shadow the destination, naming the conflicting file. Frontmatter (`---` lines, `key: value`):
`harness` (required, enabled in config), `model` (optional; known when it is a key of the active
adapter's `[models.<harness>]` or used with that harness by any role/tier in the effective config),
`skill` (optional: `none` or a skill dir under `<sstack>/skills/`), `can_hire` (`true|false`, default
false). Unknown key, missing `---`, bad value → `ConfigError("<path>: <field>: <why>")`. Name
`[a-z0-9][a-z0-9-]{0,31}`; `all`, `idle` reserved; `captain` only for `captain.md`.
`*.md.sample` and invalid member filenames are never loaded; doctor warns about invalid filenames. Doctor warns with the count of invalid log lines skipped.
The local layer's `crew/members/captain.md` wins, also in an untrusted repo, while git ignores it. In a repo
not in repos.txt, a `captain.md` that git tracks (or whose tracked state git can't tell: git missing, a
timeout, a corrupt index) is repo-controlled: it is ignored as if absent (the repo or home captain is
used) and doctor WARNs `ignored: <path>: the file is tracked by git; …` or `… could not check whether
.sstack/local/crew/members/captain.md is tracked`. It is the only local member file crew reads.

**Caps** depth: captain 0, hire by X → X.depth+1, refused if > `max_depth`. live: live non-captain
members ≥ `max_live` → refused. Both: exit 6 + escalation to captain (unless caller is captain).
A re-hire recomputes descendant depths and is refused if any would exceed the depth cap.
A member cannot hire itself or an ancestor. Disband visits every roster member, including disconnected
or cyclic entries, and stops descendants before their parents where possible.

**Config** `[crew]`: `enabled` false, `start` `"manual"`, `max_depth` 3, `max_live` 8,
`max_pair_messages` 30, `log_max_mb` 10. Accessor `crew(cfg, env)` → dict incl. `"enabled"`;
`SSTACK_CREW` in env: `"1"`/`"0"` override, anything else → ConfigError. R31: `load()` drops a
repo-layer `[crew]` table when `not trusted(root)`, and a local-layer `[crew]` (and `[memory]`) table when
`.sstack/local/config.toml` is tracked by git (`git ls-files --error-unmatch`, run only when that file has
one of those tables or a `[decider] url`); inside a git work tree an undecidable check (git missing, a
timeout, any failure but "did not match") counts as tracked. doctor WARNs for both, with `could not check
whether .sstack/local/config.toml is tracked` for the undecidable case.

**ADE capability** (data-driven, R3): `ades/crew/<adapter-name>.toml` contains top-level `kind = "cli" | "hook" | "none"`; the independently layered `ades/crew/<adapter-name>.md` holds the crew note. Both use home → repo → local precedence over template fallback. A user adapter can provide its own capability file.
- ades/crew/t3.toml: `kind = "cli"`; `[hire] cmd = ["{cli}","thread","start","--json","--provider",
  "{provider}","--model","{model}","--title","{title}",".","-"]` (brief on stdin, id from JSON
  `threadId`/`id`); `[send] cmd = ["{cli}","thread","send","{id}","-"]`; `[show] cmd =
  ["{cli}","thread","show","{id}","--json"]`, `lost = "no longer available"`; `[stop] kind =
  "tool"`, `name = "t3_thread_interrupt"`, `load_hint = "ToolSearch select:mcp__t3-code__t3_thread_interrupt"`,
  `args = { threadId = "{id}" }`. `{cli}` from the existing `[cli] path` rule.
- ades/crew/orca.toml: `kind = "hook"`; orca.hook caps `crew-hire` (stdin `{name, member, brief,
  title}` → stdout `{"id","address"}`, starts `worker-start --worktree current` in a new Run (same-Run join is not implemented), using a short instruction naming the brief file), `crew-send` (`{address, text}` → `orchestration send --to <address>`),
  `crew-show` (`{id}` → exit 0 live, 1 lost, other unknown), `crew-stop` (`{id}` → `worker-stop`;
  `stop_unknown` counts as stopped), `crew-probe` (`{}` → `orca status --json` + one orchestration
  `check --peek --json`, which does not consume mail; exit 0 on, 1 + stderr wording/link off). Existing caps untouched.
- On Windows, when Orca resolves to a `.cmd` or `.bat`, cmd.exe re-parses arguments, so `" & | < > ^ % !` and newlines are never passed on the command line: `crew-send` writes such a message to `$SSTACK_HOOK_STATE/messages/<hash>.txt` and sends `sstack crew message: read <path>`; `delegate` replaces them in the task title with spaces; any other argument containing them is refused with exit 2.
- show result: exit 0 → live; lost-marker / hook exit 1 → `lost`; anything else → `unknown` (not
  marked lost).
- T3 fire/disband print `{"ade":"t3","action":"fire","calls":[{"member","tool","load_hint","args"}]}`
  and exit 4; roster entries are already removed (D4).

**Hire brief** (`briefs/<name>.md`): member body + identity block (name, crew key, parent, depth;
"report to <parent> with `sstack-crew send <parent> … --as <name>`; when the user writes to you
directly, log it with `sstack-crew send captain … --as <name>`; dispatch your own children through
sstack as usual, they are not crew; nothing polls") + the active ADE note's `## Crew` section
(Orca inbox loop `check --wait`) + `--task` text + on re-hire of a `lost` member the last 20 log
lines involving it.


`--as` is self-asserted and is not an authorization boundary. Messages are stored verbatim, including secrets. An unknown model warns in doctor and does not prevent hire; unknown harnesses, keys and invalid values fail. Doctor reports invalid member files as FAIL when crew is on and WARN when off. No crew memory, adoption or backfill is included.
