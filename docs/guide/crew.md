# Crew mode

## What this is

Crew mode lets a Captain coordinate persistent members for one project. It is opt-in, and stores its roster and message log under your sstack home. Each linked worktree shares the primary checkout's crew.

## Before you start

```sh
export PATH="$HOME/sstack/bin:$PATH"
sstack-config sync >/dev/null
```

## Turn it on

From a git checkout, initialize the home layer, or choose the repo or local layer. Even `init --home` needs a git checkout. Repo crew settings count only for a trusted repository. Local and home settings and the environment override always count.

```sh
sstack-crew init          # local layer (or --repo)
sstack-crew init --home
SSTACK_CREW=0 sstack-crew status  # exit 3
```

When a supported environment is active, start the Captain with `/crew` or `sstack-crew captain`. Set `[crew] start = "auto"` to claim a Captain only when no live Captain exists.
The Captain follows the persona in `captain.md`: local overrides trusted repo, which overrides home. On T3, run `sstack-crew roster` from another thread to mark an unreachable Captain lost before claiming the role. Orca session liveness cannot be checked this way; use `captain --takeover` when replacing an Orca Captain.

## Members and messages

Write a Markdown member file in `~/.sstack/crew/members/` or the repository's `.sstack/crew/members/`. Trusted repo files override home files; untrusted repo member files and the entire repo `[crew]` table are ignored and doctor warns. Add the repo to `~/.sstack/repos.txt` to trust it. A hire with `--file` refuses if a higher layer would shadow the destination. The frontmatter requires a configured harness and may specify a model, skill, and whether the member can hire.

```text
---
harness: codex
can_hire: false
---
Implement backend work and report to your parent.
```

Use `sstack-crew hire <name>`, then `sstack-crew send <name> <text>`. `sstack-crew roster` checks liveness. Lost members can be hired again; failed messages can be retried by ID with `sstack-crew resend <id>`. Pending deliveries can be retried after 60 seconds, or sooner with `--force` (which may duplicate a delivery). `sstack-crew fire <name>` removes a member and its hires; `sstack-crew disband` ends the crew. The cleanup commands remain available when crew is off. On T3 a fire interrupts the thread; it remains listed.

The optional `--as` identity is self-asserted, not enforced. The roster, depth, live-member and pair-message limits guard coordination. Logs rotate at the configured size, keeping three files. Messages are stored verbatim, including any secrets.

## How to change this

The contract is [crew.md](../spec/crew.md); the implementation is `lib/sstack_crew.py`, with tests in `tests/test_crew_*.py`.
