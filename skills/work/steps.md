# Steps

`work` follows the chain `<sstack>/bin/sstack-workflow show` prints. This file holds
what each built-in step does. `show` names the order, each step's `role`, `gate`,
`on_fail`, `max_loops`, `max_agents` and `min_score`, and the layer each key came
from; `show --json` gives the same as fields. Steps are folders
(`steps/<name>/step.toml`, plus `brief.md` or `run.sh`), so a user or repo may add,
disable or reorder them: [the workflow guide](../../docs/guide/workflow.md).

Read the step's own row before doing it: a repo that set `gate = false` or
`max_agents = 2` changes what happens next, and `show` is the only place that says so.

Record every step, then do what it prints:

| step kind | record with |
|---|---|
| role step, inline step | `sstack-workflow done <step> --run <run>` (`--no-dispatch "<reason>"` to skip a dispatch) |
| command step (`run.sh`) | `sstack-workflow run <step> --run <run>` — runs it from the repo root |
| `review` | `sstack-workflow done review --run <run> --findings <run>/review/findings.json` |

- `next: <step>` — go there, and run the `do: …` line printed after it: the step's
  dispatch command, its `run` command, or "in this session".
- `done` on a role step whose role is routed **refuses** (exit 1, nothing recorded)
  until this run recorded a dispatch for it, and prints the command. Dispatch it. The
  one way past is `done <step> --no-dispatch "<reason>"`, which logs the reason in
  `progress.md`. Local roles, `max_agents = 0` steps and `--fail` need no dispatch.
- `GATE: wait for the user's yes` — stop, report, and wait. The next step starts on
  the user's yes.
- exit 2 with `STOP: ask user` — the step failed `max_loops` times, or failed with
  no `on_fail`. Stop and ask. Never loop past it.

## Unattended

`sstack-workflow unattended` prints `unattended: on` when `[unattended] enabled = true` (any layer,
the git-ignored `.sstack/local/` included) or `SSTACK_UNATTENDED=1`; `plan_gate` is `auto` or `inbox`
([config spec](../../docs/spec/config.md#unattended)). Off → everything above and below is unchanged.
On, nobody answers a gate, so each passes on its own evidence and `done` prints `GATE: unattended, …`:

- recon (gate 0) passes once `recon.md` has all six headings, each filled.
- plan (gate 1): `auto` passes when every `R#` has a check in `answer-key.md`; one without → fix the
  plan first. `inbox` prints `WAITING: plan_approval`: stop, report waiting with `kind: "plan_approval"`
  and the `plan.md` path; implement nothing.
- review (gate 3) passes when the gate step's checks are green and no Important finding is open
  (`done review` already fails the step otherwise).
- pr (gate 4) always passes: commit, push and open the PR; media still goes in the description.

## recon

1. Check the checkout: `<sstack>/bin/sstack-worktree` (linked or primary, branch,
   behind/ahead of base, dirty, gitignored files and dirs the primary has that this
   tree lacks). Missing env files → `sstack-worktree copy` copies only what the
   primary's `.worktreeinclude` lists; anything else missing goes in SYSTEM STATE,
   never copied by hand. Missing dirs (`node_modules/`) → reinstall, don't copy.
   Worktrees still share databases, ports and services: note any this task touches.
2. Sync with the base branch (fetch; note how far behind you are). Read the ticket
   if there is one (or `decisions.md` if `grill` produced this run), the house rules
   (`AGENTS.md`/`CLAUDE.md`), `.sstack/product.md`, the docs it links, and the ADRs
   and glossary covering this area: [traceability.md](traceability.md).
3. No falsifiable definition of done and no `decisions.md` → run `grill` first.
   Otherwise clarify one question at a time, only where no command can answer;
   where running something would answer it, run it or build a throwaway prototype.
4. Route the recon reading: dispatch `investigate` with `--step recon` and the recon
   questions as the brief, following [sstack § Delegation](../sstack/SKILL.md#delegation).
   `done recon` refuses without that dispatch. Many independent sources → `swarm` with
   role `scout` instead, then `done recon --no-dispatch "swarm: <n> scouts"`. Use `code-graph`
   (`detect-changes` / impact) to find what the change reaches. Read every report,
   stage variants' `<report>-<name>.md` too, and check their file pointers yourself;
   this gate stays here.
5. Write `recon.md` with exactly these headings, then **stop and report it**:
   - **SYSTEM STATE** — what exists today, with file paths.
   - **THE PATTERN / CAUSE / DIFF** — the pattern to follow, the root cause (bug),
     or the diff in behaviour wanted.
   - **THE PLAN SHAPE** — the ordered changes, roughly.
   - **THE TEST STRATEGY** — what proves it works: each check's surface (code,
     browser, mobile), how it's written and run, per [testing.md](testing.md).
   - **RISKS** — what could break, what's shared.
   - **WHAT I COULD NOT VERIFY** — say it plainly.

Then `sstack-workflow done recon --run <run>`. On `GATE: wait for the user's yes`,
the user reads the report: don't plan until they respond. A repo that set
`gate = false` on `recon` means the report goes in the reply and `work` continues.

## plan

1. No `decisions.md` in the run → answer the **Production Bar** in `plan.md` first,
   one line each: **Failure**, **State**, **Limits**, **Security**, **Compatibility**,
   **Operability**, **Setup**, **Verification**
   ([what each covers](../grill/SKILL.md#production-bar)). Skip one only as `n/a: <reason>`.
   Each real answer becomes a numbered requirement with a check. With a `decisions.md`,
   `grill` already did this.
2. Write `plan.md`: ordered, bite-sized steps. Each names the `R#` it serves
   ([traceability.md](traceability.md)), exact files, the change, the check that
   proves that step, and its **kind** (`frontend`, `backend`, `mobile`, `security`,
   `complex`, `mechanical`, `docs`, or a config hint; see
   [sstack § Delegation](../sstack/SKILL.md#delegation)). The kind picks the model,
   so the user approves the routing at this gate. One step = one verifiable unit. A
   step that spans frontend and backend is either tagged `complex` or split in two.
3. Write the **answer key** (`answer-key.md`) before any implementation, so
   correctness is defined by something the implementer can't change:
   - the success checks, each tagged `code:`, `browser:` or `mobile:` and written
     per [testing.md](testing.md): a command that exits 0 only when the outcome is
     right, or a scripted browser/device check with its expected states;
   - the expected end state (files, behaviour the commands observe);
   - protected paths: the tests/fixtures that define correctness. Copy each into
     `protected/`; write `protected/SHA256SUMS` (`shasum -a 256`, repo-relative
     paths) and `protected/mode` (`restore`, or `strict` when editing the test is
     forbidden); note the base commit in `progress.md`.

   The implementer's brief names the outcome, not the key.
4. When the step's `role` is routed, the `plan` role drafts the plan: dispatch it with
   `--step plan`, and `done plan` refuses without that dispatch. Merge any variant
   reports, and check the draft against the answer key; the gate stays here.

Then `sstack-workflow done plan --run <run>`. At `GATE: wait for the user's yes`,
the harness's plan approval (see harness notes) or an explicit "yes" in chat where
there is none, and no requirement left without a check, is the gate. Nothing gets
implemented before it.

## implement

- Per step (or group of steps of one kind): dispatch `implement` with `--step
  implement` and a brief from [brief-template.md](brief-template.md) containing the
  approved plan, plus the step's files and kind. `--step` takes the role, the brief
  and the concurrency cap from the step folder. Follow
  [sstack § Delegation](../sstack/SKILL.md#delegation); without `--hint` the kind is
  detected from `--files`.
- A failed child is retried once, one tier up, by the dispatcher itself
  (`rules.auto_escalate`); the stderr line and `index.jsonl` say so. Check the
  escalated child's diff like any other.
- Exit 3 (`local`) → implement here, step by step, checking each step. An exit 3
  from a write role holds the checkout's write lock until `done implement`, so
  record the step before dispatching another implement.
- `exit 5` (`BUSY: <run> <files>; nothing started`) → another run holds this
  checkout's write lock and nothing started. Say you are waiting on that holder,
  wait for it to record its step or finish, then dispatch again. Never kill it or
  work around it in the same tree.
- Each child writes and runs tests only for what it created or changed, test first, and
  reports one narrow command and its PASS/FAIL line.
- One implementer edits the tree at a time. `max_agents > 1` runs a group in
  parallel only when the ADE isolates children in their own checkouts and the
  steps' files are disjoint; headless, local, or overlapping files fall back to 1.
  Land each child's diff in the main checkout without reading tests or re-running
  checks. Do not run gate after each child.
- No commits, no PR from a child.

Then `sstack-workflow done implement --run <run>`. It refuses without a recorded
dispatch (an exit 3 `local` implement counts, through its write lock).

### When an assumption fails mid-build

1. **Freeze**: stop editing and dispatch nothing new.
2. **Capture before reverting**: save the failing output, `git status --porcelain`,
   `git diff` and any new untracked files to `<run>/course-correction-<n>.md`.
3. **Measure the blast radius**: which `R#`, plan steps, landed files and
   answer-key checks relied on it.
4. **Decide**: plan still holds → fix forward and note it; plan changes → amend
   `plan.md` and go back to the plan gate.
5. Never silently weaken, delete or reword an `answer-key.md` check to fit the
   code; a check that is itself wrong changes only with the user's yes. Undo only
   your own edits, after step 2.

## integrate

With two or more landed children, dispatch `integrate` once with `--step integrate`.
Write its brief from [brief-template.md](brief-template.md), naming the landed children,
leading plan steps, each narrow test command, the plan's files, protected paths and run path.
Tell the child to re-run each child's narrow command, run the answer key and the
`[project].verify` commands once, save before/after media per [testing.md](testing.md), and run `<sstack>/bin/sstack-gate --run <run>` in
its fix loop. It may make one fix round only for small mechanical fixes (imports,
types or clashes where children meet), inside the plan's files and outside protected
paths; re-run `sstack-gate` after that round. Otherwise, or if the fix still fails,
report FAIL naming the responsible child and plan step. List the integrator's own
edits separately from the children's edits.

With one child or a local implement, record
`done integrate --no-dispatch "single implementer"`. On failure record
`done integrate --fail` and send the failure brief back to implement; `loop_guard`
eventually prints `STOP: ask user`. After integrate, read only its verdict,
`<run>/gate/<n>.md`, and `git diff --stat`.

## gate

A command step: `sstack-workflow run gate --run <run>` executes
`defaults/steps/gate/run.sh`, which is `<sstack>/bin/sstack-gate --run "$SSTACK_RUN"`
from the repo root. Do this before it:

1. Restore `protected/` in `restore` mode.
2. Unless a passing `integrate` already did it, run the answer key and save before/after
   media per [testing.md](testing.md): one implementer, a local implement, or `integrate`
   disabled or skipped by `propose`. After a passing integrate, run `run gate` once and
   read its exit code only.

FAIL → the step's `on_fail` (built in: `implement`) with `<run>/gate/<n>.md`, and no
review on a failing gate. The same failure twice → change approach once and say how;
the loop cap stops the attempt after that (`STOP: ask user`).

Evidence logging is optional: `<sstack>/bin/sstack-check evidence run --run <run> -- <cmd>`,
then `evidence claim`. Once `<run>/evidence.jsonl` exists, `sstack-gate` enforces it.

## review

1. Run `review` on the diff with `--step review` (role `review`, ideally a different
   model family from the implementer). `done review` refuses without that dispatch. Its result merges variant reports; the
   reviewer's brief names integrate's own edits, asks for a close look at them, and asks for a 1–10 score on the anchored rubric.
2. Re-check every finding against the current head: reproduce it, keep it only if it
   still breaks the intent, and drop or reclassify what the current code already
   handles. Record each finding's `verified` flag — `true` only for one you
   reproduced yourself this pass.
3. Write `<run>/review/findings.json`, one row per reviewer:

   ```json
   [{"reviewer": "codex/gpt-6.1-sol", "score": 8,
     "findings": [{"title": "…", "severity": "Important", "verified": true,
                   "file": "lib/x.py", "where": "42", "evidence": "command + output"}]}]
   ```

4. `sstack-workflow done review --run <run> --findings <run>/review/findings.json`.
   It recomputes each score after dropping unreproduced findings: a verified
   Important caps that reviewer at 6, a reviewer whose Importants were all
   unverified is raised to 7 (10 when nothing verified remains), and the final score
   is the lowest across reviewers. It fails the step when the final score is below
   the step's `min_score` (default 5) or any verified Important remains.

A fail routes to the step's `on_fail` (built in: `implement`): fix, then re-review.
Read the full diff before the review user gate. Pass prints `GATE: wait for the user's yes`: report commands + results, findings,
per-reviewer and final score, and nits listed. Nothing continues until the user says
yes.

## pr

1. **Wiki.** Per [the wiki skill](../wiki/SKILL.md), add or update sstack wiki pages
   (`.sstack/wiki/`) for what this run learned that the code doesn't show (how parts connect, why a
   choice was made, gotchas), including findings children flagged in their reports. Refresh every
   page `index` marks `[stale]` whose `paths` this run changed. Then `<sstack>/bin/sstack-wiki stamp <pages you checked>`
   when any were checked, then `index` and `lint`, including after deletions; a lint error fails the step. List the pages touched in the gate report and the PR body.
2. `unslop` the diff and the PR text. Use the repo's PR template if it has one.
3. Rebase/merge base; re-run the answer key and `<sstack>/bin/sstack-gate --run
   <run> --pr` on the result; either fails → back to the implement or review step.
   A commit or rebase makes prior evidence runs stale; if `<run>/evidence.jsonl` is
   used, re-run and re-claim after the last commit before `sstack-gate --run <run> --pr`.
   Show any `MEDIA WAIVED: <reason>` line at the gate.
4. **The gate is always on** (`pr` cannot be disabled and its `gate` cannot be set
   false): the user's explicit yes (unattended: none, see above) before commit, push or PR, and before publishing
   media. Then push, open the PR, and run
   `<sstack>/bin/sstack-pr-media <pr> <run>/media/* --edit-body` right after opening,
   so the Before | After table lands in the PR description per [testing.md](testing.md).
   PR comments are only for add-ons, never the main evidence.
5. `sstack-workflow done pr --run <run>` prints `next: done`. When the PR opens (or
   the user stops the task), append `done: <PR url | reason>` as the last line of the
   run's `progress.md`; `--prune-runs` reads it.

Then hand off to `babysit`.

## A step this file does not describe

`show` lists a step whose name is not above → it came from a config layer, so read
the line it printed:

- `kind: command` (it has a `run.sh`) → `sstack-workflow run <step> --run <run>`
  records it; exit 0 passes, anything else fails and routes to its `on_fail`.
- `kind: role` → dispatch it with `--step <step>`: the step's `role` picks the
  member and its `brief.md` is the brief. Read the report and the change here, then
  record it with `done`.
- `kind: inline` with no `run.sh` → do it here, then record it with `done`.

Never skip a step you cannot classify: ask the user, or `sstack-workflow show` again
with `--json` and read its fields.
