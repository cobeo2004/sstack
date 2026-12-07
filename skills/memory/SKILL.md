---
name: memory
description: Keep verbatim, dated notes of facts, decisions and in-flight state per repo, crew or member, read them back at the start of a session, search them with the wiki and lessons, and import past sessions. Use for "remember this", "note this", "what did we decide", "what were we doing", "import my old sessions", or "backfill memory".
---

# memory

`<sstack>` is the sstack repo root: two levels up from this file's resolved path.

Memory is opt-in. Every command below exits 3 with one line naming `[memory] enabled` when it is
off: say that line once, offer `setup`'s memory row (`<sstack>/bin/sstack-memory init`), and stop.
Exit 1 is a usage or config error; exit 2 means a write failed (a lock timed out or a rename
failed): report it, nothing was written.

## Note or reflect

| What the user said or what happened | Do |
|---|---|
| A fact, a decision, who owns what, where work stopped, a handoff | `note` (this skill) |
| A correction, a dead end, "remember how X works" | `reflect` |
| How a part of the system works, for everyone, long-lived | `wiki` (or `promote` a note on the user's yes) |

A note records what happened, word for word, with a date and an author. It is never rewritten
or summarized. Lessons change how you work; the wiki explains how the code works.

## Write a note

```sh
<sstack>/bin/sstack-memory note "<text exactly as it should be kept>"
<sstack>/bin/sstack-memory note - < file.md          # long or multi-line text from stdin
```

- `--scope project` (default): this repo, every checkout and worktree of it.
- `--scope global`: every repo on this machine (preferences, standing decisions).
- `--scope crew` or `--scope member:<name>`: the project crew, or one member (in a crew, use
  `sstack-crew note`, which picks the scope for you).
- `--as <name>` sets the author; otherwise it comes from the session.
- `--replace` starts the scope afresh; the old file moves to the archive. Only on the user's ask.

Write the note in the user's words when they dictated it. Never put a secret in a note: notes are
stored as typed. The command prints the note id (`n-…`).

## Read notes back

- Start of a session: the router's start step runs `sstack-memory show --harness <h>` unless
  `## sstack memory` is already in context (a session-start hook put it there).
- `sstack-memory show [--scope <s>]... [--max-kb <n>]` prints notes newest first within the budget,
  then a pointer line when there are more.
- `sstack-memory recall <terms>...` greps notes, their archives, backfilled history, the import
  ledger, the repo and home wiki, accepted lessons and (when bridged) remember's files. Every hit
  is `<source>:<path>:<line>: text`. Narrow with `--source memory,history,ledger,wiki,lessons,remember`.
  Quote the hit with its label when you use it.

## Promote a note to the wiki

When a note turns out to describe how something works, offer to move it to the wiki. Show the
preview first; write only after the user's yes:

```sh
<sstack>/bin/sstack-memory promote <n-id> --page <page>                  # preview, writes nothing
<sstack>/bin/sstack-memory promote <n-id> --page <page> --yes            # append to an existing page
<sstack>/bin/sstack-memory promote <n-id> --page <new> --create --summary "<≤120 chars>" --yes
```

`--wiki global` targets the home wiki. The note is replaced by a one-line pointer to the page.
Never promote into `lessons` or `index`.

## Import past sessions (backfill)

1. Dry run, which writes nothing:
   `<sstack>/bin/sstack-memory backfill [--since 30d] [--source t3,claude,codex,cursor,pi]`.
   It prints sessions, messages and days per source, skipped files with reasons, the scout model,
   an estimate of tokens and calls, where each day will go, and whether consolidation can run.
2. Show the dry run to the user and ask. Stop on no.
3. On yes, rerun with `--yes`. It writes scrubbed per-day extracts and briefs and prints one
   dispatch line per day.
4. Dispatch one scout per printed line as the router's Delegation section says, within the run's
   concurrency cap. Without an ADE, `--yes --via headless` runs them itself.
5. When they have finished, run `<sstack>/bin/sstack-memory backfill --ingest` (the newest run, or
   name one). A day whose report has no summary is skipped and retried on the next ingest.

Today is never backfilled: the live bridge covers it. Reruns skip what the ledger already holds.

## Rules

- Never note, promote or backfill on your own initiative when the user said not to keep something.
- Never edit a scope file or remember's files by hand; use the commands, which lock and rename.
- Report the exit code and the printed line when a command fails; don't retry around a lock.
