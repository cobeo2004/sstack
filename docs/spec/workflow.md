# Workflow contract — step folders

Owner: `lib/sstack_config.py` (`steps()`, `source()`), `lib/sstack_workflow.py`,
`bin/sstack-workflow`. Checked by `tests/test_workflow.py`, `tests/test_doctor.py`.

The workflow is a set of step folders `steps/<name>/`, one per step, in every config layer
([config.md](config.md)). There is no `workflow.toml`: order, gates and caps are per-step keys.
`sstack-workflow` resolves the chain, tracks a run's place in it and runs command steps. It never
launches an agent — the agent follows the chain the tool prints, and stops where it says `GATE`.

## Step folder

```
<layer>/steps/<name>/
  step.toml    the step's keys, merged per key across layers (a nearer layer wins one key at a time)
  brief.md     a role step's brief: whole from the nearest layer that has one
  run.sh       a command step: whole from the nearest layer that has one, executable, exit 0 = pass
```

A layer may hold only some of a step's files: `~/.sstack/steps/review/step.toml` sets one key for
every repo, and `steps/dmm/brief.md` in a repo re-lenses a step whose `step.toml` lives in the home
layer. `enabled = false` in a nearer layer drops the step.

## `step.toml`

| key | default | meaning |
|---|---|---|
| `after` | `""` | the step this one sits immediately after; `""` is the first step (exactly one) |
| `role` | — | the role that runs it (`roles/<role>.toml`, docs/spec/config.md) |
| `gate` | `false` | stop for the user's explicit yes after this step (`pr` is always `true`) |
| `on_fail` | — | where a fail goes; absent → stop and ask |
| `max_loops` | `rules.loop_guard` (2) | fails of this step before `STOP: ask user` |
| `max_agents` | `1` | `0` = inline (no subagent), `1` = no concurrency, `N` = a cap ≤ `rules.max_parallel` |
| `min_score` | — | `1..10`; `done <step> --findings` below it fails the step |
| `skills` | `[]` | skill names added to the brief of a dispatch made with `--step <name>` ([dispatch.md](dispatch.md#skills)); a nearer layer's list replaces the whole list, so `skills = []` turns it off. Not a list of strings → ConfigError, doctor FAIL |
| `enabled` | `true` | `false` drops the step from the chain |

```toml
# .sstack/steps/review/step.toml — keep the default role and route; raise only the bar
min_score = 7
```

## Kinds

The file present decides the kind: `run.sh` → **command** step, `brief.md` → **role** step. A step
with neither is **inline**: the orchestrator runs it itself, as `pr` ("open the PR") does. Built-in
role steps carry no `brief.md` — the orchestrator writes the task's brief, as before — so their
`role` key is what makes them role steps.

A step that does not ship in the template `defaults/steps/` (a custom step) needs exactly one of `brief.md`
(plus `role`) or `run.sh`: that is a doctor FAIL, as is naming no `role` for a `brief.md`.

## Order

The chain starts at the one step whose `after` is `""`. A step is inserted immediately after its
`after` target; steps inserted after the same target run by name, before that target's declared
successor. So `steps/dmm/{step.toml,run.sh}` with `after = "implement"` gives

```
recon → plan → implement → dmm → integrate → gate → review → pr
```

A step whose `after` names a disabled step takes that step's `after`, transitively: disabling the
built-in `plan` gives `recon → implement → integrate → gate → review → pr`. Two first steps or a cycle is a
doctor FAIL; `show` then lists the steps it could not place after the chain, so nothing goes missing.

## Built-in steps (`defaults/steps/`)

Reproducing the phases the `work` skill used to hard-code:

| step | `after` | kind | `gate` | `on_fail` | `max_agents` | other |
|---|---|---|---|---|---|---|
| `recon` | `""` | role `investigate` | true | — | 3 | |
| `plan` | `recon` | role `plan` | true | — | 2 | |
| `implement` | `plan` | role `implement` | false | — | 1 | `skills = ["craft"]` |
| `integrate` | `implement` | role `integrate` | false | `implement` | 1 | |
| `gate` | `integrate` | `run.sh` → `sstack-gate --run "$SSTACK_RUN"` | false | `implement` | 0 | |
| `review` | `gate` | role `review` | true | `implement` | 2 | `min_score = 5` |
| `pr` | `review` | inline (orchestrator) | true (locked) | — | 0 | |

## `<run>/workflow.json`

The tracker's whole state; one file per run folder, written by `done` and `run`:

```json
{"current": "review", "steps": {
  "implement": {"status": "pass", "loops": 0, "score": null},
  "review": {"status": "fail", "loops": 1, "score": 4}}}
```

`status` is `pass`, `fail` or `null`; `loops` counts the step's fails; `score` is the recomputed
review score (`null` for every step without `--findings`). `progress.md` gains one line per
`done`/`run` (`implement: pass`, `review: fail (loop 1/2)`). `passes` counts a step's passes (for
`repeat`). `proposal`, when present, is what `propose` stored: `{"skip": [step], "repeat": {step: n},
"panel_size": n}`. Each `done`/`run` also appends `{"ts", "step", "gate": "pass" | "fail", "score"}` to
`<run>/outcomes.jsonl` (docs/spec/dispatch.md § Outcome records).

## `sstack-workflow` (CLI)

```
sstack-workflow show [--json]
sstack-workflow status --run <run>            # also prints `proposal: {...}` when one is stored
sstack-workflow done <step> [--fail] [--findings <json>] [--no-dispatch <reason>] --run <run>
sstack-workflow run <step> --run <run>
sstack-workflow propose --run <run> [--json <file>]
```

`propose` (run by `work` after `plan` passes; never by `done`) takes the decider's proposal
(`sstack_decider.propose`, from `<run>/plan.md` and the chain; none with `via = "heuristic"`, exit 0)
or the `--json` file, and stores it in `workflow.json` only when `bounds()` finds nothing wrong.
Otherwise it prints the errors and exits 1 with `workflow.json` unchanged. `bounds()` rejects: a key other than
`skip`, `repeat`, `panel_size` (so a gate answer such as `answer`, `approve` or `gate` is rejected);
skipping `pr` or `gate` (protecting `gate` is new: config can still disable it); a skip or repeat
naming no step in the chain, or repeating `pr`; skipping the step whose role is `implement`, or a step
named by any chain step's `on_fail`; skipping a step whose role is `review` when
`classify(changed(root))` is `security` (`security_skips()`); a `panel_size` that is not an int in 1..8.
`done` then uses the chain minus `skip`, except that it re-runs `security_skips()` each time: a skipped
review step is kept, with a stderr line, once the diff is a security change. It sends a passing step back to itself until it has passed `1 + repeat[step]` times,
and prints every gate line as before. `sstack-dispatch review` caps the panel at `panel_size` read from
`workflow.json` beside its `--report`.

`show` prints the chain with each step's kind, role, gate, `on_fail`, caps and the layer of every
key and file, plus `disabled: …` for steps dropped by `enabled = false`. `--json` prints

```json
{"chain": ["recon", "…"],
 "steps": {"recon": {"role": "investigate", "gate": true, "on_fail": null, "max_loops": 2,
                     "max_agents": 3, "min_score": null, "skills": [], "kind": "role", "brief": null, "run": null,
                     "source": {"after": "home", "role": "home"}}}}
```

## Unattended

`sstack-workflow unattended` prints `unattended: on|off` and `plan_gate: auto|inbox`
([config.md](config.md#unattended)). With it off, `done` prints exactly what the table says. On, a
passed step with `gate = true` prints a line in place of `GATE: wait for the user's yes`, and the
agent follows it:

| gate (built-in step) | unattended line | the agent |
|---|---|---|
| 0 `recon` | `GATE: unattended, passes (recon)` | continues once `recon.md` is complete |
| 1 `plan`, `plan_gate = "auto"` | `GATE: unattended, plan_gate auto: pass once every R has an answer-key check` | continues when every R has a check |
| 1 `plan`, `plan_gate = "inbox"` | `WAITING: plan_approval` | stops; reports waiting, `kind: "plan_approval"` |
| 3 `review` | `GATE: unattended, passes (review)` | continues (a fail or an Important finding already failed the step) |
| 4 `pr` | `GATE: unattended, passes (pr)` | continues |

A configured step name outside the built-ins gets the generic `passes (<step>)` line.

`status` prints `at: <current step>` and one line per step with its status, loops and score.

`done` records a result and prints what happens next, one line per outcome:

| outcome | prints | exit |
|---|---|---|
| pass, `gate = true` | `GATE: wait for the user's yes`, then `next: <step>`, `do: …` | 0 |
| pass, `gate = true`, unattended | the unattended line below, then `next: <step>`, `do: …` | 0 |
| pass, `gate = false` | `next: <step>`, `do: …` | 0 |
| pass of the last step | `next: done` | 0 |
| fail with `on_fail`, under the cap | `next: <on_fail>`, `do: …` | 0 |
| pass of a routed role step with no recorded dispatch | a message on stderr ending in the dispatch command; nothing written | 1 |
| fail reaching `max_loops`, or a fail with no `on_fail` | `STOP: ask user` | 2 |
| unknown step, unreadable `--findings` | a message on stderr | 1 |

`do:` follows every `next: <step>` (not `next: done`) and says how to do that step: a routed role
step → `sstack-dispatch <role> --step <step> --brief <run>/<step>.brief.md --report <run>/<step>.md`;
a command step → `sstack-workflow run <step> --run <run>`; any other →
`<step> in this session, then sstack-workflow done <step> --run <run>`.

**Dispatch check.** A pass (`--fail` is never refused; `--findings` is a pass) of a *routed* role
step needs a recorded dispatch, or `--no-dispatch "<reason>"`, which writes
`<step>: no dispatch (<reason>)` to `progress.md` before the pass line. Routed = step kind `role`,
`max_agents > 0`, and the role picks a member (`sstack_route.pick`), or the role is `review` with
`[dispatch] via` not `local`. A local role, `via = local`, `max_agents = 0`, and command and inline
steps are not checked. Recorded = a `run.json` with `"step": <step>` that has a line in the
`index.jsonl` of the checkout holding it (a payload printed but never carried out has none):
under `<run>/**/dispatch/*/`, or flat in this checkout's `.sstack/runs/*/` with `report_base`
under `<run>` (the run folder is in another checkout, e.g. a linked worktree). A live write-lock
holder (docs/spec/dispatch.md) owned by this run with the step's role also counts: a local
`implement` (exit 3) leaves no run.json.

A run's last step is the last of `show`'s chain. `done` also releases this run's write-lock holders
(`.sstack/runs/implement.lock`, docs/spec/dispatch.md) so the next dispatch into the checkout can
start.

`run` executes the nearest `run.sh` for a command step with `cwd` = the repo root, whatever
directory it is called from, and records its exit like `done` (exit 0 = pass). A `run.sh` whose
source is the `repo` or `local` layer runs only when the checkout is trusted (listed in
`~/.sstack/repos.txt`, like `sstack-gate`); otherwise `run` exits 1 and nothing runs. Its environment adds:

| var | value |
|---|---|
| `SSTACK_RUN` | the run folder (`--run`, absolute) |
| `SSTACK_ROOT` | the repo root (also the `cwd`) |
| `SSTACK_HOME_DIR` | the sstack install root — the clone that holds `bin/` and `defaults/`. **Not** `SSTACK_HOME`, which is the config home |

## Review score (`--findings`)

The review step writes `<run>/<step>/findings.json` — one row per reviewer — and passes its path to
`done review --findings`:

```json
[{"reviewer": "codex/gpt-6.1-sol", "score": 6,
  "findings": [{"severity": "Important", "verified": true},
               {"severity": "Nit", "verified": false}]}]
```

`important` = every finding with `severity = "Important"` that is `verified`, across reviewers. Each
reviewer's score is recomputed after verification, because the tool, not the reviewer, decides what
survived:

| the reviewer's findings | its score becomes |
|---|---|
| a verified Important | `min(score, 6)` |
| every Important dropped, at least one verified finding left | `max(score, 7)` |
| every Important dropped, nothing verified | `10` |
| no Important at all | its own score, unchanged |

`final` = the lowest recomputed score across reviewers. The step fails when `--fail` is given, when
`final < min_score`, or when `important > 0` — a verified Important routes back regardless of the
score. The tool prints `score: <final> (min of <reviewer>=<n>, …; verified Important <n>)` and
stores `final` as the step's `score`, and `patch`: sha256 of the working tree's diff from the merge base, without `index` lines (untracked files included; `null` when git cannot compute it), which
`sstack-gate --merge` compares with the PR (docs/spec/gate.md).

## Doctor rules

`sstack-doctor` prints one `workflow` line (docs/spec/doctor.md):

- **FAIL** — an `after` or `on_fail` naming no step; `on_fail` naming a disabled step; a cycle, or
  two first steps; a custom step with both or neither of `brief.md`/`run.sh`; a `brief.md` without
  `role`; `min_score` outside `1..10`; a malformed `skills` (not a list of strings); `pr` with
  `gate = false` or `enabled = false`.
- **WARN** — `max_agents` above `rules.max_parallel` or a built-in step after `pr`, naming its `after` and the file to fix or re-sync.
- **PASS** — otherwise; names the resolved chain.

## API

```python
steps(root) -> {name: {"spec": dict, "source": {key or file: layer}, "brief": Path | None,
                       "run": Path | None, "builtin": bool}}
# steps/<name>/ of every layer; step.toml merged per key, brief.md and run.sh whole from the nearest
# layer (run.sh: else the template's), builtin = ships in the template's steps/. Read here, never in load(): load() output is unchanged.
source(root, "steps", "<name>/brief.md") -> (layer, path) | None   # also step.toml, run.sh
resolved(root) -> {"chain": [name], "steps": {name: {…show --json…}}}
# the resolved chain and its steps, with `rules.loop_guard` applied as the default max_loops
```
