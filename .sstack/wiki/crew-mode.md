---
summary: How crew mode's roster, lock, hire reservation and Orca/T3 paths fit together, and the traps the reviews found
paths: lib/sstack_crew.py, defaults/ades/crew/, defaults/ades/orca.hook, skills/crew/SKILL.md
updated: 27a3575
---
# Crew mode

- Crew support lives in `defaults/ades/crew/{t3,orca}.toml`, not in the shipped ADE adapters.
  `test_configcli` pins the retired bytes of `ades/t3.toml`, so editing that file breaks sync for
  users who changed their copy.
- Every roster and log read-modify-write happens under `crew.lock`; delivery and hire launches run
  outside it. A hire writes a `hiring` entry with a token first and finishes or rolls back under the
  lock. The entry expires at launch timeout + 30 s; at exactly the timeout a slow launch could be
  re-hired and orphan a thread.
- A re-hire under a new parent moves the subtree before the launch is confirmed. Hires whose caller
  sits under a `hiring` member are refused, or a failed launch rolls back and leaves the new member
  past `max_depth`. Depth always comes from the parent chain, not the stored `depth`.
- `log.jsonl` is read as bytes and decoded line by line: a crash can cut a UTF-8 character, and
  decoding the whole file first made every `send` fail.
- On Orca the Captain's address is its `ORCA_AGENT_SESSION_ID`, members' are `dispatchId`s.
  `worker-show` can't check a session, so the Captain is skipped in `roster` liveness; replacing a
  dead Orca Captain needs `captain --takeover`.
- The Orca probe uses `check --peek`. Plain `check` consumes the mailbox (see [orca-ade](orca-ade.md)).
- On Windows, `orca.cmd` runs through cmd.exe, which re-parses argv: `"`, `&`, `|`, `<`, `>`, `^`,
  `%`, `!` and newlines escape Python's quoting. `crew-send` hands such text over as a file under
  `$SSTACK_HOOK_STATE/messages/`; titles are sanitized; any other such argument exits 2.
- A repo layer's `[crew]` table, member files and `captain.md` count only when the repo is in
  `~/.sstack/repos.txt`. The local layer is always trusted.
- Unverified live: Orca same-Run join, `check --peek`, `send --to` address forms, Windows.
- With `[memory]` on, `sstack-crew note`, hire briefs and automatic crew events use the memory
  store; see [memory](memory.md). Memory failures go to stderr and never change a crew exit code.
