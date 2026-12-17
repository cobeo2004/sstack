---
name: sstack
description: Entry point for any engineering request (build, fix, refactor, speed up, review, explain, set up a repo, diagram, "what went wrong") and for "/sstack". Picks the right sstack skill or playbook, loads repo context and accepted lessons, and enforces gates, verification and delegation rules. Use before starting engineering work. When the request is already one clear task, the route is usually `work`.
---

# sstack

The router for the sstack skill stack. Read this first on any engineering task, pick a route, then follow that skill.

`<sstack>` in every sstack skill means the sstack repo root: two levels up from
this file's resolved path (skills are symlinked; resolve the link, e.g.
`readlink -f` on this file). Tools live in `<sstack>/bin/`.

## Start of every task

1. Run `<sstack>/bin/sstack-dispatch ade`. It fails or returns no `name` → there is
   no ADE: use the harness note and say so once. Otherwise read its `note`: the
   active ADE's delegation, browser, device and capture procedure.
2. Read the repo's `AGENTS.md` and/or `CLAUDE.md`.
3. Read `.sstack/product.md` if it exists, then the sstack wiki indexes: `~/.sstack/wiki/index.md`
   (`$SSTACK_HOME/wiki/` when set), then `.sstack/wiki/index.md`. Open a wiki page only when the
   task needs it, never up front. In a linked worktree, read the primary checkout's copy of any of
   these this checkout lacks (`git worktree list --porcelain`, first entry). No product.md anywhere
   and more than a one-liner → say once that `setup` would create it, then carry on.
4. Load accepted lessons from both scopes and follow them:
   `<sstack>/bin/sstack-lessons list --status accepted --scope repo` and `... --scope global`;
   then run `<sstack>/bin/sstack-memory show --harness <h>` unless `## sstack memory` is already in
   context (exit 3 = memory off: skip it). Once the task's files are known, add `--paths <file>...` to
   the lessons list so a lesson pinned to other files does not load. A line ending `[stale]` was
   learned at a commit that has changed those files since: re-check it against the code before
   following it, and drop or re-`reflect` it if it no longer holds.
5. Say back, in one or two sentences, the user's goal and the smallest change you
   expect to meet it. Don't wait for confirmation unless the evidence rules out
   what they asked for; then show it and stop.

## Route the request

| Request | Go to |
|---|---|
| `/crew`, captain mode, or `sstack-crew status` exits 0 with `you:` not `none` | `crew` |
| Make a repo agent-ready, new or existing ("set up", "onboard this repo") | `setup` |
| Fuzzy idea, "brainstorm", "help me think this through" | `grill` (fuzzy opening), then `work` |
| Stress-test a plan or design, "grill me" | `grill` |
| "Prototype", "sketch it to decide" | `grill`; its prototype settles the question |
| New or changed behaviour | `work` → playbook `feature` |
| A defect to reproduce and fix ("bug", "broken", "regression") | `work` → `bug-fix` |
| "Just find the cause", "debug this", a flaky test | `debug` (the fix then goes to `work` → `bug-fix`) |
| Behaviour-preserving restructure (rename, extract, dedupe, move) | `work` → `refactor` |
| How to write it: "keep it simple", "over-engineered?", a better test | `craft` |
| Measured slowness | `work` → `perf` |
| Spans several PRs | `work` → `multi-phase` |
| Replace something everywhere, a schema or stored-data migration | `migrate`, inside `work` → `multi-phase` when it spans PRs |
| Review a diff or PR, "are we sure?" | `review` |
| "Security review", "is this vulnerable", audit auth or secrets | [`security-review`](../security-review/SKILL.md) |
| PR status, CI red, review comments to handle | `babysit` |
| Run the runs I list while I sleep, "do these overnight" | `overnight` |
| How does X work | `how` |
| Why is X this way, who decided | `why` |
| One question that needs many independent looks | `swarm` |
| Architecture / sequence / data-flow / state picture | `diagram` |
| Impact of a change, dependency graph, "what does this touch" | `code-graph` |
| Best practices for this stack, "link skills to this repo" | `practices` |
| Clean up a diff or prose before a PR | `unslop` |
| Read or write the sstack wiki, "add this to the wiki", stale pages | `wiki` |
| The user corrects you, you hit a dead end, "remember how X works" | `reflect` |
| "Remember this", "note this", "what did we decide" (facts, decisions, in-flight state) | `memory` |
| A fully specified one-line edit | do it, then the verification gate |

Nothing fits → use `work` with the closest playbook and say which steps you dropped. Domain skills
(framework, design, platform) are not sstack's: `practices` finds them for this repo and links them in `[practices]`.

## Follow the steps

The workflow is a chain of step folders (`steps/<name>/step.toml`), resolved across
the config layers. `work` reads it with `<sstack>/bin/sstack-workflow show` and
follows the order that prints; a repo may add, disable, reorder or re-gate steps
([workflow guide](../../docs/guide/workflow.md)).

Open a todo list in chain order. Copy the chosen playbook's steps (or the skill's
steps) into it **verbatim** before any task-specific items. A step you decide not to
do stays in the list, marked `skip: <reason>`. Repo overrides in `.sstack/playbooks/`
apply on top (see `work`).

## Gates

- A gate is a stop: report, then wait for the user. Gates belong to this session.
  They come from the chain: `sstack-workflow done|run` prints `GATE: wait for the
  user's yes` after a step with `gate = true`, and the `pr` step's gate cannot be
  configured off. `STOP: ask user` (exit 2) is the loop cap: report, then ask.
- Before any gate, read every child's report **and** the change itself: `git diff`,
  or `git -C <child worktree> diff` when the child ran in its own checkout. Never
  pass a child's self-report through as your own claim.
- A routed child never approves its own gate, never commits, never opens a PR.
- Irreversible or outward-facing actions (push, PR, deploy, delete data, messages
  to people) always need the user's explicit yes, even mid-playbook.
- `overnight` is one exception: starting it is the user's yes for the gates in the runs it lists, this
  session only; its never list still stops a run. Unattended mode (`sstack-workflow unattended` says `on`) is the other.
- Any ADE or config change you make ends with: ask the user, then `sstack-doctor --smoke`.

## Verification gate

Run the check, read its output, then claim. Never claim from "should work", a
child's summary, or a truncated tail. Check order:

1. The repo's existing tests (`verify` in `.sstack/project.toml` first).
2. Typecheck / build.
3. A narrow command that exercises the change directly.
4. Manual check of the real surface (run the app, call the endpoint).

Report what you ran and what it printed. If a check could not run, say so plainly.

## Delegation

Dispatch a role; never pick a model by hand.

- Write the brief from [brief-template.md](../work/brief-template.md), then run
  `<sstack>/bin/sstack-dispatch <role> --brief <file> --report <file> [--title <t>]
  [--hint <kind>] [--files <paths>...]`. Roles: `scout`, `investigate`, `plan`,
  `implement`, `integrate`, `review`. Task scratch (briefs, reports, logs, notes) goes inside the
  task's run folder, never a new top-level folder under `.sstack/runs/`; dispatches
  whose `--report` sits there nest under it automatically.
- Inside `work`, add `--step <name>` instead of retyping the step: its `role` is the
  default role, its `brief.md` the default brief, its `skills` are added to the brief, and the cap
  is `min(max_agents, [rules] max_parallel)` (`0` = inline); over-cap members queue, never drop.
- Routing maps the kind (`--hint` or detected from `--files`) to a tier, then to a
  harness and model. `<sstack>/bin/sstack-dispatch routes` lists the routes;
  `--dry-run` prints the resolved one. Pass the kind from the plan.
- Read the exit code:
  - `0` — read the report, then verify it yourself.
  - `1` / `2` — stop at the next gate and report what failed; don't silently redo it
    here.
  - `3` — the role is local: do it in this session. On exit 3, read the printed skills
    (`skills:` lines) before starting.
  - `4` — nothing started. Stdout is the payload `{ade, role, readonly, run_dir,
    max_parallel, calls}`:
    1. **Start** the calls in `calls`, from that one payload: load its `tool` with
       `load_hint`, then call it with `args` unchanged. Start at most
       `max_parallel` at once; start the next as each one is recorded.
    2. **Wait** for each child's own completion signal. Never poll.
    3. **Collect**: a read-only child usually runs in a mode that can't write files.
       Save its final message and pass `--report-from <saved-file>` to `record`
       to fill a missing or empty report.
    4. **Record** each with the first exit that matches: `--exit 2` if the child
       timed out, `--exit 1` if it failed or left no report (a final message passed with `--report-from` is a report), else `--exit 0`. Fill `<CHILD_THREAD_ID>` in the record command with the child's id from the delegate tool's result (`childThreadId`), or drop both `--session-kind` and `--session` (an unfilled placeholder makes `record` exit 1); a harness that is not T3 replaces or drops the two `--session-kind`/`--session` flags per its own session id and kind. A `record` that exits `4` prints the next tier's payload: same
       procedure. Read each report and verify it: launch success is not task success.
  - `5` — `BUSY: <holder run> <files>; nothing started`: another run holds this
    checkout's write lock. Say you are waiting on that holder, wait for it to record
    its step or finish, then dispatch again. Never kill it or work around it in the
    same tree.
- A write child may run in its own checkout (`isolation: "worktree"` on T3). That
  checkout starts from the last commit, so uncommitted edits and ignored files
  (`.sstack/runs/`) are not there. Give every brief and report an absolute path, and
  commit or otherwise make reachable whatever the child needs before dispatch. Once
  it finishes, land its diff (`git -C <child worktree> diff`, path or branch from the
  tool result) in this checkout; `integrate` or `gate` checks it, per steps.md.
- Write roles take a per-checkout lock, `.sstack/runs/implement.lock`: one writer per tree. The
  last `record`, a headless return, or any `sstack-workflow done <step>` releases it; a holder older
  than `[dispatch] timeout_min` is stale. Parallel implement (`max_agents > 1`) needs an ADE that
  isolates children and disjoint files; land each diff unchecked, `integrate` checks them together.
- Headless dispatch blocks until the child finishes; to run several, start each in the background.
- A `work` step with a routed role is dispatched with `--step`, or `sstack-workflow done`
  refuses it. Swarm as recon → `done recon --no-dispatch "swarm: <n> scouts"`. The payload
  is the call: no native subagent, OMC `executor` or harness rule for another spawn tool.
- Reading outside a step: fan out only at about five or more sources (files, PRs, logs).

## Principles

Before writing code, read [craft](../craft/SKILL.md). Read a principle file in full before applying
it, and name the principle when it changed a decision.

- [prove-it-works](principles/prove-it-works.md) — before saying done, or reporting any state.
- [fix-root-causes](principles/fix-root-causes.md) — debugging; any guard, retry or workaround.
- [laziness](principles/laziness.md) — sizing a diff, tempted to add a layer or option.
- [model-the-domain](principles/model-the-domain.md) — stateful or branchy code, a second boolean.
- [sequence-verifiable-units](principles/sequence-verifiable-units.md) — multi-step work, sweeps, stacking commits.
- [test-behavior-not-implementation](principles/test-behavior-not-implementation.md) — writing or keeping a test.
- [separate-before-serializing-shared-state](principles/separate-before-serializing-shared-state.md) — concurrent writers, parallel children.
- [guard-the-context-window](principles/guard-the-context-window.md) — large outputs, many files, long sessions.

## Harness

Skills use generic verbs ("ask the user", "todo list", "spawn a native subagent"). Your harness's note
names the concrete tool: [claude](harness-notes/claude.md), [codex](harness-notes/codex.md), [cursor](harness-notes/cursor.md), [pi](harness-notes/pi.md).
Browser, device and capture come from the active ADE's note first. Other harnesses: use the nearest equivalent and say which.

## Reply

Short declarative sentences. Lead with the outcome. Every claim carries its
evidence (command + result) or is labelled a guess. Link only things you produced
or read this session.

---
Adapted from pstack `poteto-mode` (michael-denyer/pstack-claude @ 91ab921, MIT),
superpowers verification-before-completion (MIT), and the user's phased-work.
