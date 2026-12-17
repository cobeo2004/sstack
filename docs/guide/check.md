# Deterministic checks

## What this is

`sstack-check` runs the deterministic checks `work` relies on: `redgreen` proves a test failed for
the right reason before a change and passed after it, `evidence` records commands and the claims
made from them, `prose` catches a rewrite that dropped a number, link, path, command or caveat, and
`instructions` lints `AGENTS.md` and `CLAUDE.md`. When `<run>/evidence.jsonl` exists, `sstack-gate`
enforces the evidence log ([gate guide](gate.md#what-it-checks)). The contract is
[docs/spec/check.md](../spec/check.md).

## Before you start

Every block on this page assumes sstack's commands are on `PATH`, as after
[Install](getting-started.md#install), and works with `SSTACK_HOME` and `TMPDIR` unset:

```sh
export PATH="$HOME/sstack/bin:$PATH"   # where getting-started.md cloned sstack
sstack-config sync >/dev/null          # your ~/.sstack profile, as sstack-install creates it
```

Every command block runs in a git repo with one empty commit. Create the run directory first; it
must exist and live under `.sstack/runs/` or outside the repo.

## redgreen

`red` records a failing test only when it failed for the missing behaviour (not on a timeout, an
exit 0, zero tests, or a syntax, import or name error). `green` needs the same argv and cwd as an
earlier red record:

```sh
mkdir -p .sstack/runs/demo
cat > test_demo.py <<'EOF'
import unittest

class T(unittest.TestCase):
    def test_answer(self):
        self.assertEqual(1, 2)
EOF
sstack-check redgreen red --run .sstack/runs/demo -- python3 -B -m unittest test_demo.py
cat > test_demo.py <<'EOF'
import unittest

class T(unittest.TestCase):
    def test_answer(self):
        self.assertEqual(1, 1)
EOF
sstack-check redgreen green --run .sstack/runs/demo -- python3 -B -m unittest test_demo.py
```

```text
# expect
PASS redgreen: red recorded
PASS redgreen: green passed
```

A red that failed for another reason fails and records nothing:

```sh
mkdir -p .sstack/runs/demo
sstack-check redgreen red --run .sstack/runs/demo -- python3 -c "import nope"   # exit 1
```

## evidence

`evidence run` records a command and the tree fingerprint before and after it; `evidence claim`
records what the output proves, citing one or more run ids. `verify` re-checks the latest claim of
every id:

```sh
mkdir -p .sstack/runs/demo
out=$(sstack-check evidence run --run .sstack/runs/demo -- python3 -c "print('ok')")
run_id=$(printf '%s\n' "$out" | sed -n 's/^PASS evidence: run //p')
sstack-check evidence claim --run .sstack/runs/demo --id R1 --text "prints ok" --status verified --cites "$run_id"
sstack-check evidence verify --run .sstack/runs/demo
```

A claim may be `partial` or `not_verified` instead, but then `--not-verified` must say what was not
proven. Editing, adding, deleting or chmod-ing a file, or committing, makes a run stale. Recover by
running the command again and re-claiming the same id; the latest claim per id is the one judged:

```sh
mkdir -p .sstack/runs/demo
out=$(sstack-check evidence run --run .sstack/runs/demo -- python3 -c "print('ok')")
run_id=$(printf '%s\n' "$out" | sed -n 's/^PASS evidence: run //p')
sstack-check evidence claim --run .sstack/runs/demo --id R1 --text "prints ok" --status verified --cites "$run_id"
printf 'changed\n' > notes.txt
sstack-check evidence verify --run .sstack/runs/demo   # exit 1
out=$(sstack-check evidence run --run .sstack/runs/demo -- python3 -c "print('ok')")
run_id=$(printf '%s\n' "$out" | sed -n 's/^PASS evidence: run //p')
sstack-check evidence claim --run .sstack/runs/demo --id R1 --text "prints ok" --status verified --cites "$run_id"
sstack-check evidence verify --run .sstack/runs/demo
```

```text
# expect
FAIL evidence: 1 claim(s), 1 run(s)
PASS evidence: 1 claim(s), 2 run(s)
```

A corrupt log fails closed and names the line. Move the file aside and re-run; never hand-edit it:

```sh
mkdir -p .sstack/runs/demo
sstack-check evidence run --run .sstack/runs/demo -- python3 -c "print('ok')"
printf '{"v":1\n' >> .sstack/runs/demo/evidence.jsonl
sstack-check evidence verify --run .sstack/runs/demo   # exit 1
mv .sstack/runs/demo/evidence.jsonl .sstack/runs/demo/evidence.jsonl.bak
sstack-check evidence run --run .sstack/runs/demo -- python3 -c "print('ok')"
sstack-check evidence verify --run .sstack/runs/demo
```

```text
# expect
FAIL evidence: evidence.jsonl line 2: …
PASS evidence: 0 claim(s), 1 run(s)
```

## prose

`prose --before <old> --after <new>` compares the invariants of two files: links, inline code,
filenames, numbers with units and caveats. Exit 1 lists every value that dropped; filler in the
new text warns and leaves the exit code unchanged:

```sh
tmp=$(mktemp -d)
printf 'The retry waits 1200 ms and is only tested on Linux.\n' > "$tmp/before.md"
printf 'The retry waits 1.2 s, tested on Linux.\n' > "$tmp/after.md"
sstack-check prose --before "$tmp/before.md" --after "$tmp/after.md"   # exit 1
printf 'I hope this helps. The retry waits 1200 ms and is only tested on Linux.\n' > "$tmp/clean.md"
sstack-check prose --before "$tmp/before.md" --after "$tmp/clean.md"
```

```text
# expect
PASS prose: no drops
WARN line 1: I hope this helps
```

## instructions

`instructions` lints the repo's `AGENTS.md` and `CLAUDE.md` (or the named files): size, a command
in the top half of a long file, paths that exist, and dated pitfall bullets:

```sh
cat > AGENTS.md <<'EOF'
# AGENTS.md

Run `python3 -m unittest` before sending a change.
EOF
sstack-check instructions
```

A stale path fails:

```sh
cat > AGENTS.md <<'EOF'
# AGENTS.md

See [the guide](docs/missing.md).
EOF
sstack-check instructions   # exit 1
```

## How to change this

- Contract: [docs/spec/check.md](../spec/check.md); code: `lib/sstack_check.py`, `bin/sstack-check`.
- The doctor's `instructions` and `coding craft` checks call the same code in
  [doctor.md](doctor.md); `sstack-gate` enforces the evidence log ([gate.md](gate.md)).
- Skill text: `skills/work/testing.md`, `skills/work/steps.md`, `skills/unslop/SKILL.md`.
- Tests: `python3 -m unittest discover -s tests -p test_check.py`, then
  `python3 -m unittest discover -s tests -p test_docs.py`.
