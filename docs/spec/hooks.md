# Hooks contract

One entry point for every harness hook: `bin/sstack-hook`. Each harness's hook config runs it with
the harness's JSON payload on stdin; it normalizes the payload and does the work. It never fails
the agent's session on bad input: unparsable or non-object stdin → exit 0.

```
sstack-hook post-edit     --harness claude|codex|cursor|pi [--print-normalized]
sstack-hook session-start --harness claude|codex|cursor|pi [--print-normalized]
sstack-hook session-end   --harness claude|codex|cursor|pi [--print-normalized]
```

`--print-normalized` prints the normalized JSON (below) on stdout and exits 0, doing nothing else.

## Normalized form

```
{"harness": "<h>", "event": "post-edit" | "session-start" | "session-end", "cwd": "<abs dir>",
 "transcript": "<path>" | null, "files": ["<abs path>", ...]}
```

`files` is empty for `session-start` and `session-end`. Relative paths are joined to `cwd`. `cwd` falls back to the
hook process's cwd when the payload has none.

| harness | cwd | transcript | files (post-edit) |
|---|---|---|---|
| claude | `cwd` | `transcript_path` | `tool_input.file_path` |
| codex | `cwd` | `transcript_path` | `tool_input.file_path`, else every `*** Add File:`, `*** Update File:` and `*** Move to:` path in `tool_input.command` (the `apply_patch` text; codex sends no path field) |
| cursor | `workspace_roots[0]` | `transcript_path` (may be null) | `file_path` |
| pi | `cwd` | `session_file` | `input.path` |

Payload fixtures: `tests/fixtures/payloads/hook-<harness>-<event>.json`. Each has a `_source` field:

| fixture | source |
|---|---|
| claude, codex, cursor | recorded from a real hook run on 2026-11-09 (claude, codex-cli 0.167.0, cursor-agent 2026.09.28), paths scrubbed |
| pi | defined by `defaults/hooks/pi-sstack.ts`; pi has no shell hooks, so the extension builds this payload from pi's `tool_result` / `session_shutdown` events (field names from pi's `docs/extensions.md`) |
| `cursor-session-end-no-transcript` | hand-made: cursor's `transcript_path` is null when transcripts are off |
| `<harness>-session-start` (all four) | defined from each harness's docs (claude/codex `SessionStart`, cursor `sessionStart`, pi's `before_agent_start` through the extension); not recorded |

## post-edit

Reads `check` from the repo's `.sstack/project.toml` (top level, a shell command with a `{path}`
placeholder; see [config.md](config.md)). No repo, no `check` → exit 0. `check` comes from the
repo, so it runs only in a repo the user registered: its root, or its primary checkout's, is a line
of `~/.sstack/repos.txt` (`setup` adds it once the user picks that row). An unregistered repo prints
`sstack-hook: <root> is not in ~/.sstack/repos.txt; check skipped` to stderr and exits 0. For each normalized file
that exists inside the repo, runs `check` with `sh -c` in the repo root. `{path}` (bare or already
quoted, `"{path}"` / `'{path}'`) becomes `"$1"` and the repo-relative path is passed as `$1`, so a
file name is never parsed as shell. A deleted file or one outside the repo is skipped. Each run gets
120 s; on timeout its whole process group is killed and it counts as a failure (`timed out after 120s`).

Any failure: stderr gets `sstack-hook: check failed: <path>` plus the command's output, one block
per failing file. Exit code:

| harness | on failure | why |
|---|---|---|
| claude, codex | exit 2 | both feed exit 2 + stderr back to the agent |
| pi | exit 2 | the extension turns a non-zero exit into `isError: true` plus the stderr text on the tool result |
| cursor | exit 0 | `afterFileEdit` output is not fed back to the agent; stderr lands in Cursor's hook log |

Shell-made edits fire no edit hook on any harness, so the same `check` belongs in CI too.

## session-start

Prints the opt-in memory injection (see [memory.md](memory.md)) on stdout, which each harness adds
to the session's context. It prints nothing and exits 0 when `[memory]` is off, when the config is
bad, when `SSTACK_MEMORY_BRIDGE` is set (the bridge's own summarizer child), when there is nothing to
inject, or on any error: a start hook never fails or adds noise to a session. Outside a git repo
only the global scope is read.

| harness | wired by | output |
|---|---|---|
| claude | `SessionStart` in `~/.claude/settings.json` | plain text: `## sstack memory`, then the notes |
| codex | `SessionStart` in `~/.codex/hooks.json` | plain text: notes only |
| pi | the extension's `before_agent_start`, once per session | plain text: notes, then remember's files; the extension sends it as a hidden `sstack-memory` message |
| cursor | not wired (cursor drops `sessionStart` `additional_context`); `sstack-memory show --harness cursor` is the route | `{"additional_context": "<text>"}` |

Notes come first (newest first, then the last 3 days of history). On pi and cursor, remember's files
follow when the remember bridge is on, in remember's order: `identity.md`, `core-memories.md`,
`today-<today>.md`, `now.md`, `recent.md`, `archive.md`. A symlinked file, or one git tracks, is
skipped, as remember does. The whole text stays within `[memory] inject_max_kb`; what doesn't fit is
replaced by one `… N more entries: sstack-memory recall` line. Claude and Codex get notes only:
remember loads its own files there. The wiki and lessons are never injected.

## session-end

No transcript → stderr `reflect: skipped (no transcript)`, exit 0. Otherwise runs
`bin/sstack-reflect-hook` with `{"cwd", "session_id", "transcript_path"}` on stdin
(`session_id` = the payload's `session_id`, else the transcript path) and exits 0;
`sstack-reflect-hook` detaches its background pass at once and does nothing unless
`[reflect] auto = true`. Each pass writes `.sstack/runs/reflect/<YYYYMMDD-HHMMSS>/`; its dispatch
nests at `dispatch/<HHMM>-<role>/`, and the per-session offsets live in
`.sstack/runs/reflect/state.json`. When that file is missing, the old
`.sstack/runs/reflect-state.json` is read once. `sstack-reflect-hook` also stays a Claude
`SessionEnd` entry point of its own: it reads Claude's payload as is.

On `pi` and `cursor` only, session-end then hands the payload to the memory bridge
(`sstack_memory.bridge_spawn`, [memory.md](memory.md#session-end-bridge)), with or without a
transcript. While `[memory]` is off, or inside the bridge's own scout (`SSTACK_MEMORY_BRIDGE`), it
does nothing and prints nothing. With memory on, a skip (bridge off, no transcript) prints
`sstack memory bridge: skipped: <reason>` to stderr and logs it; otherwise it starts
`bin/sstack-memory bridge --foreground` detached and returns at once. Any error is swallowed; the
exit code stays 0.

## Hook snippets

Each harness note (`skills/sstack/harness-notes/<h>.md`) has one row per hook: `| post-edit hook |`
and `| end-of-session hook |`, a snippet or `none: <reason>` (`tests/test_skills.py` `HOOK_ROWS`).
`sstack-install` prints the snippets for each harness whose skill dir exists and writes no harness
settings. The `| session-start hook |` row is the exception: memory is opt-in, so
`sstack-memory init` prints its snippet instead of `sstack-install`.
