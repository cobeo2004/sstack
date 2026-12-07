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
