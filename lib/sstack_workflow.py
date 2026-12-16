"""sstack-workflow (docs/spec/workflow.md): resolve the step chain from `steps/<name>/` folders,
track a run's place in it (`status`, `done`) and run a command step (`run`). It never launches an
agent: the agent follows the chain the tool prints."""
import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import sstack_ade as A
import sstack_config as C
import sstack_route as R

NO_STEPS = f"no steps: {C.SYNC} or add steps/<name>/ (docs/spec/workflow.md)"

REPO = Path(__file__).resolve().parent.parent
GATE = "GATE: wait for the user's yes"
STOP = "STOP: ask user"
WAITING = "WAITING: plan_approval"  # unattended, plan_gate = inbox: stop; the caller approves the plan
IMPORTANT = "important"


def kind(s: dict) -> str:
    """The file present decides the kind: run.sh → command, brief.md → role. A built-in role step
    carries no brief.md (the orchestrator writes the task brief), so a role with no files is a role
    step too; a built-in with neither is inline (the orchestrator runs it itself)."""
    return "command" if s["run"] else ("role" if s["brief"] or s["spec"].get("role") else "inline")


def enabled(specs: dict) -> set[str]:
    return {n for n, s in specs.items() if s["spec"].get("enabled", True) is not False}


def step_skills(name: str, spec: dict) -> list[str]:
    """The step's `skills`: skill names added to a dispatch's brief with --step <name>."""
    v = spec.get("skills", [])
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise C.ConfigError(f"steps/{name}: skills must be a list of skill names")
    return list(v)


def _kids(specs: dict) -> dict[str, list[str]]:
    """{after: [step]}, each `after` resolved past disabled steps; a target's inserted steps come
    first, by name, then its declared successor."""
    on = enabled(specs)
    kids: dict[str, list[str]] = {}
    for n in on:
        a = specs[n]["spec"].get("after") or ""
        seen = set()
        while a and a in specs and a not in on and a not in seen:
            seen.add(a)
            a = specs[a]["spec"].get("after") or ""
        kids.setdefault(a, []).append(n)
    for v in kids.values():
        v.sort(key=lambda n: (specs[n]["builtin"], n))
    return kids


def order(specs: dict) -> list[str]:
    """The chain from the one first step (`after = ""`): each step sits immediately after its target.
    Steps a cycle leaves out are not listed; doctor FAILs that config."""
    kids, out, seen = _kids(specs), [], set()

    def walk(parent: str) -> None:
        for n in kids.get(parent, []):
            if n not in seen:
                seen.add(n)
                out.append(n)
                walk(n)

    walk("")
    return out


def resolved(root: Path | None) -> dict:
    """{"chain": [name], "steps": {name: {role, gate, on_fail, max_loops, max_agents, min_score,
    skills, kind, brief, run, source}}} — the workflow this repo's layers describe, with
    `rules.loop_guard` as the default max_loops."""
    specs = C.steps(root)
    loop_guard = int(C.load(root).get("rules", {}).get("loop_guard", 2))
    steps = {}
    for name, s in specs.items():
        spec = s["spec"]
        steps[name] = {
            "role": spec.get("role"),
            "gate": True if name == "pr" else bool(spec.get("gate", False)),
            "on_fail": spec.get("on_fail") or None,
            "max_loops": int(loop_guard if spec.get("max_loops") is None else spec["max_loops"]),
            "max_agents": int(spec.get("max_agents", 1)),
            "min_score": spec.get("min_score"),
            "skills": step_skills(name, spec),
            "kind": kind(s),
            "brief": str(s["brief"]) if s["brief"] else None,
            "run": str(s["run"]) if s["run"] else None,
            "source": s["source"],
        }
    chain = order(specs)
    chain += [n for n in sorted(specs) if n in enabled(specs) and n not in chain]
    return {"chain": chain, "steps": steps}


def score(rows: list[dict]) -> tuple[int | None, int, list[str]]:
    """Each reviewer's score recomputed after verification: a verified Important caps it at 6; a
    reviewer whose Importants were all dropped is raised to 7, or to 10 when nothing it found was
    verified. Final = the lowest of them; `important` = verified Importants."""
    scores, important, shown = [], 0, []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        found = r.get("findings") or []
        verified = [f for f in found if f.get("verified")]
        vimp = [f for f in verified if str(f.get("severity", "")).lower() == IMPORTANT]
        uimp = [f for f in found if not f.get("verified") and str(f.get("severity", "")).lower() == IMPORTANT]
        n = int(r.get("score") or 0)
        if vimp:
            n, important = min(n, 6), important + len(vimp)
        elif uimp:
            n = max(n, 7 if verified else 10)
        scores.append(n)
        shown.append(f"{r.get('reviewer') or '?'}={n}")
    return (min(scores) if scores else None), important, shown


def _write_json(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def read_state(run_dir: Path, chain: list[str]) -> dict:
    """<run>/workflow.json, or a fresh one at the first step. A run's place survives a re-read; a
    missing or corrupt file starts fresh rather than failing the step."""
    try:
        st = json.loads((run_dir / "workflow.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    if not isinstance(st, dict) or not isinstance(st.get("steps"), dict):
        st = {}
    st.setdefault("current", chain[0] if chain else "done")
    st.setdefault("steps", {})
    return st


def write_state(run_dir: Path, st: dict) -> None:
    _write_json(run_dir / "workflow.json", st)


def progress(run_dir: Path, line: str) -> None:
    p = run_dir / "progress.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def release(root: Path, run_dir: Path) -> None:
    """Drop the write-lock holders this run owns, so the next dispatch into this checkout starts.
    The lock is dispatch's; this is its lock_release() keyed by the run folder."""
    import sstack_dispatch as D  # lazy: dispatch imports this module
    try:
        owner = run_dir.resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        return
    D.lock_release(root, owner)


def outcome(run_dir: Path, step: str, gate: str, score) -> None:
    """A gate result line in <run>/outcomes.jsonl, beside dispatch's member lines."""
    run_dir.mkdir(parents=True, exist_ok=True)
    with (run_dir / "outcomes.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "step": step, "gate": gate, "score": score}) + "\n")


PROPOSAL_KEYS = ("skip", "repeat", "panel_size")
LOCKED = ("pr", "gate")  # never skipped by a proposal; config alone can still disable gate


def bounds(p, wf: dict, root: Path) -> list[str]:
    """Why a workflow proposal is out of bounds ([] = in bounds): unknown keys (a gate answer among
    them), skipping pr or gate, an unknown step, repeating pr, skipping review on a security change,
    or a panel_size outside 1..8."""
    if not isinstance(p, dict):
        return ["a proposal is a JSON object"]
    errs = [f"unknown key {k!r} (allowed: {', '.join(PROPOSAL_KEYS)}; a proposal never answers a gate)"
            for k in p if k not in PROPOSAL_KEYS]
    chain, skip, repeat = wf["chain"], p.get("skip", []), p.get("repeat", {})
    if not isinstance(skip, list) or not all(isinstance(x, str) for x in skip):
        errs, skip = errs + ["skip must be a list of step names"], []
    if not isinstance(repeat, dict):
        errs, repeat = errs + ["repeat must be a table of step = n"], {}
    steps = wf["steps"]
    for x in skip:
        fixers = sorted(n for n in chain if steps[n]["on_fail"] == x)
        errs += [f"skip {x}: {x} is locked"] if x in LOCKED else [f"skip {x}: no such step"] if x not in chain else \
            [f"skip {x}: {x} is the implement step"] if steps[x]["role"] == "implement" else \
            [f"skip {x}: the on_fail target of {', '.join(fixers)}"] if fixers else []
    for x, n in repeat.items():
        if x == "pr" or x not in chain:
            errs.append(f"repeat {x}: {'pr is locked' if x == 'pr' else 'no such step'}")
        if type(n) is not int or n < 1:
            errs.append(f"repeat {x}: {n!r} is not a whole number >= 1")
    n = p.get("panel_size", 1)
    if type(n) is not int or not 1 <= n <= 8:
        errs.append(f"panel_size {n!r} is not a whole number from 1 to 8")
    if security_skips(skip, wf, root):
        errs.append("skip review: this is a security change; review stays")
    return errs


def security_skips(skip: list, wf: dict, root: Path) -> list[str]:
    """The review steps in `skip` that must run: the diff is a security change. Checked by propose and
    again by every advance, since the plan's tree is clean and the code comes later."""
    rs = [x for x in skip if (wf["steps"].get(x) or {}).get("role") == "review"]
    return rs if rs and R.classify(R.changed(root)[0]) == "security" else []


def propose(root: Path, run_dir: Path, path: str | None) -> int:
    """Store a reshape proposal (the decider's, or --json FILE) in workflow.json after the bounds
    check; out of bounds → exit 1 and workflow.json unchanged."""
    import sstack_decider as DC  # lazy: only propose asks the decider
    wf = resolved(root)
    if path:
        try:
            p = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print(f"sstack-workflow: --json {path}: {e}", file=sys.stderr)
            return 1
    else:
        plan = run_dir / "plan.md"
        p = DC.propose(C.load(root), plan.read_text(errors="replace", encoding="utf-8") if plan.is_file() else "", wf["chain"])
        if p is None:
            print("proposal: nothing proposed (decider off or no reply); the chain stays")
            return 0
    if errs := bounds(p, wf, root):
        print("sstack-workflow: proposal rejected:\n" + "\n".join(f"  {e}" for e in errs), file=sys.stderr)
        return 1
    st = read_state(run_dir, wf["chain"])
    st["proposal"] = p
    write_state(run_dir, st)
    progress(run_dir, f"proposal: {json.dumps(p, sort_keys=True)}")
    print(f"proposal stored: {json.dumps(p, sort_keys=True)}")
    return 0


def routed(root: Path, spec: dict) -> bool:
    """A role step that sstack-dispatch hands to a member: not inline (max_agents 0), and its role
    routes to one (`review` always does, as a panel, unless dispatch.via = local)."""
    if spec["kind"] != "role" or not spec["role"] or spec["max_agents"] <= 0:
        return False
    cfg = C.load(root)
    if spec["role"] == "review":
        return cfg.get("dispatch", {}).get("via") != "local"
    return R.pick(cfg, spec["role"], None, [])[0] is not None


def dispatch_cmd(run_dir: Path, step: str, spec: dict) -> str:
    q = lambda p: shlex.quote(str(p))
    return (f"sstack-dispatch {spec['role']} --step {step} --brief {q(run_dir / f'{step}.brief.md')} "
            f"--report {q(run_dir / f'{step}.md')}")


def dispatched(root: Path, run_dir: Path, step: str, role: str) -> bool:
    """Did this run dispatch `step`? A run.json with `step` that has an index.jsonl line (record ran,
    so the payload was carried out): nested under <run>/**/dispatch/*/, or flat in this checkout's
    .sstack/runs/*/ with its report under <run> (the run folder is in another checkout). A live write
    lock this run holds for `role` (a local, exit-3 implement) counts too."""
    import sstack_dispatch as D  # lazy: dispatch imports this module
    run_dir = run_dir.resolve()

    def recorded(d: Path) -> bool:
        ss = next((p for p in d.parents if p.name == ".sstack"), None)
        try:
            idx = (ss / "runs" / "index.jsonl").read_text(encoding="utf-8").splitlines()
            want = d.relative_to(ss.parent).as_posix()
            return any(json.loads(l).get("run_dir") == want for l in idx if l.strip())
        except (OSError, ValueError, AttributeError):
            return False

    def ours(f: Path) -> bool:
        try:
            run = json.loads(f.read_text(encoding="utf-8"))
            return isinstance(run, dict) and run.get("step") == step and recorded(f.parent)
        except (OSError, ValueError):
            return False

    def under(base: str) -> bool:
        b = Path(base) if os.path.isabs(base) else root / base
        return b.resolve().is_relative_to(run_dir)

    if any(ours(f) for f in run_dir.glob("**/dispatch/*/run.json")):
        return True
    for f in (root.resolve() / ".sstack" / "runs").glob("*/run.json"):
        try:
            base = json.loads(f.read_text(encoding="utf-8")).get("report_base")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(base, str) and ours(f) and under(base):
            return True
    try:
        owner = run_dir.relative_to(root.resolve()).as_posix()
    except ValueError:
        return False
    holders = D._lock_read(root / D.RUNS / D.LOCK)["holders"]
    ttl = float(C.load(root).get("dispatch", {}).get("timeout_min", 30)) * 60  # dispatch drops older holders
    return any(isinstance(h, dict) and h.get("owner") == owner and h.get("role") == role
               and h.get("local", True) and time.time() - float(h.get("started") or 0) <= ttl for h in holders)


def do_line(root: Path, run_dir: Path, wf: dict, step: str) -> str:
    """How the agent does `step`: its dispatch command, `sstack-workflow run`, or itself."""
    spec = wf["steps"].get(step)
    if spec is None:  # an on_fail naming no step: doctor FAILs that config
        return f"do: {step} (no such step)"
    if spec["kind"] == "command":
        return f"do: sstack-workflow run {step} --run {shlex.quote(str(run_dir))}"
    if routed(root, spec):
        return f"do: {dispatch_cmd(run_dir, step, spec)}"
    return f"do: {step} in this session, then sstack-workflow done {step} --run {shlex.quote(str(run_dir))}"


def gate_line(root: Path, step: str) -> str:
    """What a passed step with `gate = true` prints. Unattended (docs/spec/workflow.md § Unattended)
    the gate resolves itself, except the plan's on `plan_gate = "inbox"`; otherwise GATE, unchanged."""
    u = C.unattended(C.load(root))
    if not u["enabled"]:
        return GATE
    if step == "plan":
        return f"GATE: unattended, plan_gate auto: pass once every R has an answer-key check" \
            if u["plan_gate"] == "auto" else WAITING
    return f"GATE: unattended, passes ({step})"


def advance(root: Path, run_dir: Path, wf: dict, step: str, failed: bool = False,
            findings: str | None = None, no_dispatch: str | None = None) -> int:
    """Record one step's result, print what the agent does next, and exit 0, 2 at the loop cap, or 1
    when a routed role step passes with no recorded dispatch (`no_dispatch` = the reason to skip it)."""
    st = read_state(run_dir, wf["chain"])
    prop = st.get("proposal") if isinstance(st.get("proposal"), dict) else {}
    skip = prop.get("skip") or []
    if keep := security_skips(skip, wf, root):
        print(f"sstack-workflow: proposal skip {', '.join(keep)} dropped: this is a security change; review stays",
              file=sys.stderr)
        skip = [x for x in skip if x not in keep]
    chain = [s for s in wf["chain"] if s not in skip]  # the effective chain
    steps = wf["steps"]
    if step not in chain:
        print(f"sstack-workflow: no step {step!r} in the chain ({' → '.join(chain) or NO_STEPS})",
              file=sys.stderr)
        return 1
    spec = steps[step]
    at = chain.index(step)
    entry = st["steps"].setdefault(step, {"status": None, "loops": 0, "score": None})
    entry.setdefault("loops", 0)
    entry.setdefault("score", None)
    ok = not failed
    if findings:
        try:
            rows = json.loads(Path(findings).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print(f"sstack-workflow: --findings {findings}: {e}", file=sys.stderr)
            return 1
        final, important, shown = score(rows)
        entry["score"] = final
        import sstack_gate  # lazy: only a review records the change it saw
        entry["patch"] = sstack_gate.fingerprint(root)  # sstack-gate --merge holds when the PR differs
        ok = ok and important == 0 and (final is None or final >= int(spec["min_score"] or 0))
        print(f"score: {final if final is not None else '-'} (min of {', '.join(shown) or 'no reviewers'}; "
              f"verified Important {important})")
    if ok and no_dispatch is None and routed(root, spec) and not dispatched(root, run_dir, step, spec["role"]):
        print(f"sstack-workflow: {step} is a {spec['role']} step and this run recorded no dispatch for it. "
              f"Dispatch it, or pass --no-dispatch \"<reason>\" to skip it and say why:\n"
              f"{dispatch_cmd(run_dir, step, spec)}", file=sys.stderr)
        return 1
    line = gate_line(root, step) if ok and spec["gate"] else None  # before any write: a bad value fails clean
    if ok:
        entry["status"] = "pass"
        entry["passes"] = int(entry.get("passes") or 0) + 1
        nxt = chain[at + 1] if at + 1 < len(chain) else None
        if entry["passes"] < 1 + int((prop.get("repeat") or {}).get(step, 0)):
            nxt = step  # a proposal's repeat: pass this step n more times
        outcome(run_dir, step, "pass", entry["score"])
        st["current"] = nxt or "done"
        write_state(run_dir, st)
        if no_dispatch is not None:
            progress(run_dir, f"{step}: no dispatch ({no_dispatch})")
        progress(run_dir, f"{step}: pass" + (f" score {entry['score']}" if entry["score"] is not None else ""))
        if line:
            print(line)
        print(f"next: {nxt or 'done'}")
        if nxt:
            print(do_line(root, run_dir, wf, nxt))
        release(root, run_dir)
        return 0
    entry["status"] = "fail"
    entry["loops"] = int(entry["loops"] or 0) + 1
    outcome(run_dir, step, "fail", entry["score"])
    progress(run_dir, f"{step}: fail (loop {entry['loops']}/{spec['max_loops']})")
    if entry["loops"] >= spec["max_loops"] or not spec["on_fail"]:
        st["current"] = step
        write_state(run_dir, st)
        print(STOP)
        release(root, run_dir)
        return 2
    st["current"] = spec["on_fail"]
    write_state(run_dir, st)
    print(f"next: {spec['on_fail']}")
    print(do_line(root, run_dir, wf, spec["on_fail"]))
    release(root, run_dir)
    return 0


def show(root: Path, as_json: bool = False) -> int:
    wf = resolved(root)
    if as_json:
        print(json.dumps({"chain": wf["chain"], "steps": {n: wf["steps"][n] for n in wf["chain"]}}, indent=2))
        return 0
    for n in wf["chain"]:
        s = wf["steps"][n]
        print(f"{n}  {s['kind']}{' ' + s['role'] if s['role'] else ''}  gate {'on' if s['gate'] else 'off'}  "
              f"on_fail {s['on_fail'] or '-'}  max_loops {s['max_loops']}  max_agents {s['max_agents']}  "
              f"min_score {s['min_score'] if s['min_score'] is not None else '-'}")
        print(f"    source: {', '.join(f'{k}={v}' for k, v in s['source'].items()) or '-'}")
        if s["brief"]:
            print(f"    brief: {s['brief']}")
        if s["run"]:
            print(f"    run: {s['run']}")
    if off := [n for n in sorted(wf["steps"]) if n not in wf["chain"]]:
        print(f"disabled: {', '.join(off)}")
    return 0


def status(root: Path, run_dir: Path) -> int:
    wf = resolved(root)
    if not wf["chain"]:
        print(f"sstack-workflow: {NO_STEPS}", file=sys.stderr)
        return 1
    st = read_state(run_dir, wf["chain"])
    print(f"at: {st['current']}")
    if isinstance(st.get("proposal"), dict):
        print(f"proposal: {json.dumps(st['proposal'], sort_keys=True)}")
    for n in wf["chain"]:
        e = st["steps"].get(n) or {}
        bits = [e.get("status") or "todo", f"loops {e.get('loops') or 0}/{wf['steps'][n]['max_loops']}"]
        if e.get("score") is not None:
            bits.append(f"score {e['score']}")
        print(f"{n}: {' '.join(bits)}")
    return 0


def unattended(root: Path) -> int:
    u = C.unattended(C.load(root))
    print(f"unattended: {'on' if u['enabled'] else 'off'}\nplan_gate: {u['plan_gate']}")
    return 0


def cmd_run(root: Path, run_dir: Path, step: str) -> int:
    """Exec the nearest run.sh with the repo root as cwd and SSTACK_RUN / SSTACK_ROOT /
    SSTACK_HOME_DIR in the environment; exit 0 passes, like `done`."""
    wf = resolved(root)
    if step not in wf["steps"]:
        print(f"sstack-workflow: no step {step!r} ({', '.join(sorted(wf['steps'])) or NO_STEPS})", file=sys.stderr)
        return 1
    path = wf["steps"][step]["run"]
    if not path:
        print(f"sstack-workflow: {step} has no run.sh (kind: {wf['steps'][step]['kind']}); only a "
              "command step can be run", file=sys.stderr)
        return 1
    if step not in wf["chain"]:
        print(f"sstack-workflow: {step} is disabled (sstack-workflow show)", file=sys.stderr)
        return 1
    if wf["steps"][step]["source"].get("run") in ("repo", "local") and not C.trusted(root):
        print(f"sstack-workflow: {root} is not in {C.home_dir() / 'repos.txt'}; a repo's run.sh runs only "
              "in a trusted checkout (docs/spec/workflow.md)", file=sys.stderr)
        return 1
    env = {**os.environ, "SSTACK_RUN": str(run_dir), "SSTACK_ROOT": str(root), "SSTACK_HOME_DIR": str(REPO)}
    try:
        try:
            code = subprocess.run(A.launch(path), cwd=root, env=env).returncode
        except PermissionError:
            code = subprocess.run([A.sh(), path], cwd=root, env=env).returncode
    except OSError as e:  # ShMissing included
        print(f"sstack-workflow: {path}: {e}", file=sys.stderr)
        return 1
    return advance(root, run_dir, wf, step, failed=code != 0)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="sstack-workflow",
        description="Resolve the step chain from steps/<name>/ folders and track a run's place in it "
                    "(docs/spec/workflow.md). Never launches an agent; the step's gate is printed for "
                    "the agent to wait on.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("show", help="the resolved chain: order, kind, gate, caps, and each key's layer")
    p.add_argument("--json", action="store_true", help="machine-readable")
    sub.add_parser("unattended", help="whether unattended mode is on and its plan_gate (docs/spec/config.md)")
    p = sub.add_parser("status", help="where a run is: the current step and every step's state")
    p.add_argument("--run", required=True, metavar="RUN", help="run folder")
    p = sub.add_parser("done", help="record a step's result and print the next step (or STOP)")
    p.add_argument("step")
    p.add_argument("--fail", action="store_true", help="the step failed: on_fail, or STOP")
    p.add_argument("--findings", metavar="JSON", help="a review step's findings.json; the score is recomputed")
    p.add_argument("--no-dispatch", metavar="REASON", help="record a routed role step nobody dispatched, "
                   "and why (progress.md)")
    p.add_argument("--run", required=True, metavar="RUN", help="run folder")
    p = sub.add_parser("propose", help="after plan: store the decider's (or --json) skip/repeat/panel_size "
                       "proposal in workflow.json, if it passes the bounds check")
    p.add_argument("--run", required=True, metavar="RUN", help="run folder")
    p.add_argument("--json", metavar="FILE", help="a proposal file instead of asking the decider")
    p = sub.add_parser("run", help="run a command step's run.sh and record its exit")
    p.add_argument("step")
    p.add_argument("--run", required=True, metavar="RUN", help="run folder")
    a = ap.parse_args(argv)
    root = C.git_root(Path.cwd())
    if root is None:
        print("sstack-workflow: not in a git repo", file=sys.stderr)
        return 1
    try:
        if a.cmd == "show":
            return show(root, a.json)
        if a.cmd == "unattended":
            return unattended(root)
        run_dir = Path(a.run).resolve()
        if a.cmd == "status":
            return status(root, run_dir)
        if a.cmd == "run":
            return cmd_run(root, run_dir, a.step)
        if a.cmd == "propose":
            return propose(root, run_dir, a.json)
        return advance(root, run_dir, resolved(root), a.step, a.fail, a.findings, a.no_dispatch)
    except C.ConfigError as e:
        print(f"sstack-workflow: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
