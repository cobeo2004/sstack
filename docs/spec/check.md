# sstack-check — contract

Owner: `lib/sstack_check.py`; entry point: `bin/sstack-check` (with `bin/sstack-check.cmd` on
Windows). Tests: `tests/test_check.py`. The exit code is the verdict: **0 PASS, 1 FAIL, 2 usage or
setup error**. A setup error records nothing and changes no state.

## Synopsis

```text
sstack-check redgreen red|green --run <run-dir> [--timeout <s>] [--json] -- <argv...>
sstack-check evidence run --run <run-dir> [--timeout <s>] [--partial <why>] [--json] -- <argv...>
sstack-check evidence claim --run <run-dir> --id <id> --text <text> --status verified|partial|not_verified [--cites <run-id>]... [--not-verified <text>] [--json]
sstack-check evidence verify --run <run-dir> [--json]
sstack-check prose --before <file> --after <file> [--json]
sstack-check instructions [<file>...] [--json]
```

## Exit codes

| exit | meaning |
|---|---|
| `0` | PASS |
| `1` | FAIL (a check found a problem, or a log is corrupt) |
| `2` | usage or setup error: bad flag, missing `--` or command, unknown/abbreviated flag, unstartable command, not a git repo, unreadable or non-UTF-8 input, timeout not a finite number greater than 0, run dir not usable, empty `--partial` reason, symlinked `evidence.jsonl` or `redgreen.jsonl`, or secret-shaped text in argv or claim text |

Exit `2` records nothing: no run, claim or redgreen record is appended and no command runs.
`--timeout` defaults to 300 seconds.

## Output

The first line of stdout is `PASS <subcommand>: …` or `FAIL <subcommand>: …`, followed by one line
per problem (and `WARN line <n>: …` lines for prose filler). `--json` prints one JSON object
instead:

```json
{"check": "evidence", "ok": true, "exit": 0, "errors": [], "warnings": [], "summary": "…"}
```

Extra keys (for example `run_id`, `checked`, `label`) may be present. Warnings never change the
exit code.

## Running commands

Commands are argv lists, never a shell (`shell=False`). The child runs in its own process group,
with stdin closed (`DEVNULL`). On timeout the whole process group is killed and the command is
reported as timed out. Output goes to a temporary file, not a pipe, so a surviving grandchild
cannot hold the read open. The whole output is decoded with `utf-8`/`replace` and scrubbed so
classification sees all of it, while only the last 40 scrubbed lines are printed to stderr. Output
is never stored in a record or log.

## Secrets

The environment is inherited by the child and is never recorded. An argv element or claim text
(`--id`, `--text`, `--not-verified`) matching the scrub rules is refused with exit `2` without
echoing it: the error names only its position and says "pass secrets through the environment".
Secret-shaped text printed by a child is redacted before the stderr tail is printed and never
enters a log file.

## `redgreen`

State file: `<run-dir>/redgreen.jsonl` (a symlink, including a dangling one, is refused as a setup
error, exit `2`), appended only through the locked writer. Records are objects
`{"v": 1, "ts": …, "argv": [...], "cwd": <repo-relative>, "exit": <int>}`.

`red` runs the command and fails, in this order, when it timed out, exited 0 ("the test passed
before the change"), ran zero tests, or failed for the wrong reason (a `SyntaxError`,
`IndentationError`, `ImportError`, `ModuleNotFoundError` or `NameError` at the start of a line:
`failed with <name>, not the missing behaviour`). Otherwise it appends a red record and PASSes.
An assertion message that merely mentions one of those names is still a valid red failure.

`green` requires a valid red record with the exact same `argv` and `cwd`; without one it FAILs
("no red run for this exact command") and does not run the command. It then FAILs on a timeout,
a non-zero exit, or zero tests, and PASSes otherwise. Zero-test detection and the wrong-reason
detection use the runner output patterns in the implementation; an existing corrupt
`redgreen.jsonl` fails closed through the JSONL loader below before anything runs.

## `evidence.jsonl`

Append-only records under `<run-dir>/evidence.jsonl`, written only through the locked append.

Run record:

```json
{"v": 1, "type": "run", "id": "r-<8 hex>", "ts": "…", "argv": ["…"], "cwd": "…",
 "exit": 0, "timed_out": false, "secs": 0.1, "scope": "full", "why": "",
 "tree": "<sha256>", "tree_after": "<sha256>"}
```

Claim record:

```json
{"v": 1, "type": "claim", "id": "<id>", "ts": "…", "text": "…",
 "status": "verified", "cites": ["r-…"], "not_verified": ""}
```

**Fingerprint.** `tree` is the sha256 of `json.dumps([head, rows], sort_keys=True)`: `head` is the
git `HEAD` commit (or `"unborn"`), and `rows` is the sorted list of
`[path, status, kind, sha256-or-null]` over `git status --porcelain=v1 -z --untracked-files=all
--no-renames`, so staged renames appear as a delete plus an add and `status` carries the two-letter
porcelain code. `path` is git's raw path; git uses `/` on every platform, so a backslash is a
literal filename character on POSIX. `kind` is `link:<target>` for a symlink, `x` for an executable
file, `f` for a regular file, `dir` for a directory (a nested git repository or dirty submodule,
hashed by a nested fingerprint to depth 5, falling back to hashing all non-`.git` files when the
inner `git status` fails) and `-` for an absent path. `.sstack/runs` and everything below it is
excluded, so appending to the evidence log does not change the tree. A failed `git status` is a
setup error, not an empty tree.

**Run dir.** `--run` must exist and be a directory under `<repo>/.sstack/runs/`, or outside the
repository, so its log cannot mutate the fingerprint. A symlinked `evidence.jsonl` (including a
dangling symlink) is a setup error.

**Validity.** `load_jsonl` opens the file read-only, takes the lock, reads all bytes, and fails
closed with `evidence.jsonl line <n>: <why>` (or `redgreen.jsonl line <n>: <why>`) when the file
does not end in a newline, any line is blank, invalid UTF-8 or invalid JSON, or is not an object;
invalid JSON includes the non-standard constants `NaN`/`Infinity`/`-Infinity`, deeply nested input
that exceeds the recursion limit, and lone UTF-16 surrogates in any string field (so a later
verdict write cannot fail); for evidence it also validates `v == 1`, the record type, required keys
and their types (`secs` must be a finite number), and that run ids are unique. Corrupt logs fail
with exit `1`; nothing is appended and no command runs. Recovery: move the file aside and re-run;
never hand-edit it.

**`run`.** Load any existing log (corrupt fails closed), fingerprint the tree before and after
executing the command, then append the run record and print `run <id>` (also `run_id` in JSON).
`--partial <why>` records `scope: "partial"` with that reason, and an empty or whitespace-only
`--partial` is a setup error (exit `2`, nothing recorded); otherwise scope is `"full"`. It exits 0
only when the command exited 0 and did not time out; failed and timed-out runs are still recorded,
with exit `1`.

**`claim`.** Validate against all runs and the current tree before appending anything:
`partial` and `not_verified` need non-empty `--not-verified` text. `verified` needs at least one
`--cites` run; every cited run must exist, not have timed out, have exited 0, have scope `full`,
have `tree == tree_after` ("the command changed the tree; run it again"), and have
`tree == current_tree` ("stale: the repo changed since; re-run it, then claim again"). Any
problem fails with exit `1` and appends nothing.

**Invalidation and latest claim.** Editing, adding, deleting, chmod-ing a file or committing
changes the fingerprint and makes earlier runs stale. A claim `id` may be appended again; the
latest claim per `id` is the one judged, so re-running and re-claiming the same id recovers from a
stale claim. `evidence verify` loads the log (a missing file is a setup error), re-checks the
latest claim of every id, and prints `<n> claim(s), <m> run(s)`.

## `prose`

Normalize both files with NFKC, `’` → `'`, and CRLF → LF. Extract invariants from `--before` in
order, masking each kind before the next: fenced blocks (ignored), links (`URL`, `MDLINK`), inline
code (`CODE`), filenames (`FILE`), ordered-list markers (ignored), numbers with optional units
(`NUM`, where `1,200 ms` = `1200 ms` = `1200ms`, including version tokens such as `v1.2.3`), and
caveats counted per category (`negation`, `condition`, `risk`).

A link, inline code span, filename or number+unit is kept if it is present in the same set for
`--after` or appears as a whole token anywhere in the normalized `--after`, fenced blocks
included. Whole-token fallback requires number boundaries that exclude an adjacent word character,
digit separator or sign (`200 ms` does not match inside `1,200 ms`, `5` not inside `3.5` or `-5`),
and filename boundaries that exclude an adjacent path or word character or hyphen (`cfg.toml` does
not match inside `old-cfg.toml`). Absolute filenames such as `/etc/app/config.toml` are extracted
too. Numbers compare as sets, so removing one copy of a repeated value is not a drop, while moving
from `5 ms` to `5 s` is. Caveats compare by count per category, so rewording within a category
passes and removing one fails. Exit `1` lists every drop as `dropped number: …`, `dropped link: …`,
`dropped code: …`, `dropped file: …` or `dropped caveat (<category>): …`.

Filler in `--after` outside fenced blocks is reported as `WARN line <n>: …` without changing the
exit code: "I hope this helps", "Great question", "Certainly!", "it is important to note", "in
order to", "due to the fact that", "as an AI", "feel free to", "needless to say". A missing or
non-UTF-8 file is exit `2`.

## `instructions`

Lint `AGENTS.md` / `CLAUDE.md` in the repository root (or `Path.cwd()` outside git), deduped by
resolved path, or explicit files. An explicitly named missing file or a non-UTF-8 file is exit
`2`. With no instruction files the result is PASS ("no instruction files"). Problems read
`<file>:<line>: …`:

- **Size:** more than 200 lines (`<file>:201: exceeds 200 lines (<n>)`) or more than 12288 bytes
  (`<file>:1: exceeds 12288 bytes (<n>)`).
- **Commands:** only for files over 40 lines. At least one command must appear in the top half
  (`line <= lines // 2`): a `sh`/`bash`/`shell` fenced block, or an inline code span of two or
  more words starting with a common tool (`python python3 pip uv pytest npm pnpm yarn bun npx node
  make cargo go just docker git gh mvn gradle bundle rake dotnet swift`) or starting with `./`,
  `bin/` or `scripts/`. For a shell fence, its first non-blank content line (not the opening fence
  line) must be in the top half. Files of 40 lines or fewer skip this check.
- **Paths:** Markdown link targets, and inline code-span or `sh`-fence tokens containing `/`.
  Markdown link targets are URL-unquoted (`%20` → space) before checking. Strip `#anchor`, `:line`
  and trailing punctuation. Skip URLs, `mailto:`/`tel:`/`data:` URIs, SCP-style git URLs
  (`user@host:path`), leading `/ ~ $ @ - #`, tokens containing any of `< > * { } | = …`, `.env*`,
  paths accepted by `git check-ignore -q`, and lines containing `never`, `don't`, `do not` or
  `sstack-check: ignore`. Skip a token whose first path segment contains a dot and is not an
  existing folder in the root (so `golang.org/x/...` and `ghcr.io/org/app:1.2.3` are skipped). A
  token with no file extension counts only when its first path segment is an existing folder in
  the root (so `origin/main` is skipped). A path missing relative to both the file's folder and
  the root is `<file>:<line>: path not found: <X>`.
- **Pitfalls:** under a Markdown heading matching
  `(?i)\b(?:pitfalls?|gotchas?|lessons?|gets? wrong)\b`, each top-level bullet (`- ` or `* `)
  needs a `YYYY-MM` or `YYYY-MM-DD` date.

## Limits

Ignored files are not seen by the fingerprint. The checker cannot see external services or judge
whether a test is any good. It guards against mistakes and staleness, not deliberate tampering
with the log.
