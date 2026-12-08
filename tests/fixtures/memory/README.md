# memory test fixtures

`_source`: written for sstack's own tests. Nothing here is remember's code.

- `remember-0.43/`, `remember-0.44/`, `remember-badheader/`: fake remember installs. Each has a
  `.claude-plugin/plugin.json` with a version and a `pipeline/entry_header.py` stub, a few lines of
  our own that print an entry-header ERE the way `python3 -m pipeline.entry_header --ere entry` does
  in remember 0.43.1. `remember-badheader/` prints an ERE that does not match `## 09:05 | b`.
- `store/.remember/`: the file layout of a remember 0.43.1 project store as observed on
  2026-12-07 (names only; contents are made up). `tmp/session-slug` holds `/repo`, which tests
  replace with the temp repo path.
- `store-external/.remember/`: external mode (`config.json` present) with one slug directory.
- `transcripts/`: one small transcript per backfill source; tests copy them into the temp HOME and
  replace `/repo` with the temp repo path. Every text is a `*-marker` string, never a real session.
  - `claude/`, `codex/`, `cursor/`: written in the key layout recorded from real files on this
    machine (claude-code, codex-cli, cursor-agent; 2026-12-07), contents made up.
  - `pi/`: **from the documented v3 format, not recorded** (pi is not installed here). It has a fork:
    `e3` is an abandoned branch, the active branch ends at `e6`.
  - `t3/`: **from documented format, not recorded**: `list.json` is `t3 thread list --json`,
    `show-<id>.json` is `t3 thread show <id> --messages N --json` (key names checked against T3
    Code's CLI on 2026-12-07). `tests/fakes/fake_cli.py` prints them when `FAKE_T3_DIR` is set.
