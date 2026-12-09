# Wiki

## What this is

The sstack wiki is a folder of short, linked Markdown pages about a codebase: how its parts connect,
why they are the way they are, and the gotchas the code doesn't show. Agents read a generated
`index.md` (one line per page) and open a page only when the task needs it, so the wiki stays cheap
to consult. `sstack-wiki` rebuilds the index, lists backlinks and lints the links. The dashboard
shows the same pages as a read-only link graph ([dashboard.md](dashboard.md)).

It is called "the sstack wiki" everywhere so it isn't confused with `code-review-graph wiki`.

## Before you start

Every block on this page assumes sstack's commands are on `PATH`, as after
[Install](getting-started.md#install), and works with `SSTACK_HOME` and `TMPDIR` unset:

```sh
export PATH="$HOME/sstack/bin:$PATH"   # where getting-started.md cloned sstack
```

## Where it lives

There are two wikis, one per scope, picked with `--scope repo` (the default) or `--scope global`:

- **repo**: `<repo>/.sstack/wiki/`, about this codebase.
- **global**: `~/.sstack/wiki/` (`$SSTACK_HOME/wiki/` when `SSTACK_HOME` is set), about you and
  practice that holds in any repo.

In a linked worktree, the repo wiki is the worktree's own `.sstack/wiki/` when it holds at least one
page. Otherwise it is the primary checkout's, when the primary has a `.sstack/` folder. An empty
folder in the worktree never hides the primary's pages.

## Page format

A page is any `*.md` file directly in the wiki folder, except `index.md`. There are no subfolders.
A page's name is its file name without `.md`. It starts with optional frontmatter:

```text
---
summary: How login sessions are minted and refreshed
paths: lib/auth/**, web/login.tsx
updated: 3f9c2ab
---
```

- `summary`: one line, at most 120 characters. It becomes the page's line in `index.md`.
- `paths`: the globs the page is about, separated by `, ` (comma and space).
- `updated`: required for repo pages, set by `sstack-wiki stamp` to the short SHA of HEAD when
  checked against the code, not the doc commit. It must be 4–40 hex characters. Global pages and
  `lessons.md` are exempt. A change under `paths` makes the page stale.

Link pages with ordinary relative links, `[tokens](tokens.md)`. Links inside code spans and code
blocks don't count, and neither do URLs. A link to a missing page inside the wiki folder is a
broken link. A link from one scope's wiki into the other's is a cross-scope link and is an error:
the repo wiki and the global wiki never link each other. Links that leave the wiki folder for
anything else (for example `../product.md`) are allowed and ignored.

## Commands

`sstack-wiki index` writes `index.md` from the page summaries. `sstack-wiki backlinks <page>`
prints the pages that link to a page. `sstack-wiki lint` checks links, the index and page size:

```sh
mkdir -p .sstack/wiki
printf -- '---\nsummary: How sessions are minted\npaths: lib/auth/**\n---\n\nTokens: [tokens](tokens.md).\n' > .sstack/wiki/auth.md
printf -- '---\nsummary: Token format and rotation\n---\n\nUsed by [auth](auth.md).\n' > .sstack/wiki/tokens.md
sstack-wiki stamp auth tokens
sstack-wiki backlinks tokens
sstack-wiki lint
```

```text
# expect
stamped auth.md updated=…
stamped tokens.md updated=…
wrote <repo>/.sstack/wiki/index.md (2 pages, 0 stale)
auth.md
lint: 0 errors, 0 warnings
```

Lint prints `ERROR` lines, then `WARN` lines, then a count, and exits 1 when there is any error:

```sh
mkdir -p .sstack/wiki
printf -- '---\nsummary: A page with a dead link\n---\n\nSee [gone](gone.md).\n' > .sstack/wiki/a.md
sstack-wiki stamp a
sstack-wiki lint   # exit 1
```

```text
# expect
ERROR a.md: broken link gone.md
```

Errors are a broken link, a cross-scope link, and an `index.md` that is out of sync with the pages
(also when it is missing). Warnings are an orphan page (nothing links to it), a summary over 120
characters, a page over 150 lines, a page with no frontmatter summary, stale markers in `index.md`
that are out of date (`WARN index.md: stale markers out of date; run sstack-wiki index`), and an old
lessons file next to the wiki copy. A commit that touches a page's `paths` makes lint warn until you
re-check the page and stamp it. Missing or malformed `updated` and edits without a new stamp are
errors. An unresolvable SHA and stale paths warn; `--strict` makes them errors. Use `--base REF`
to compare against the merge-base rather than HEAD.

`stamp --all` selects missing, malformed and stale stamps; `--force` permits dirty files under a
page's paths. Stamping refuses dirty paths by default, invalid names, `lessons.md`, global scope,
and a repo without a commit. `history <page>` lists committed versions. `revert <page>` restores
the previous version, `revert <page> --to SHA` selects the newest version checked at or before a
code commit, and `revert <page> --commit SHA` selects a document commit. Revert refuses a page whose file differs from HEAD (including untracked, ignored and
assume-unchanged edits), invalid names, a symlinked `index.md` and missing versions; repo scope changes the page and generated index in the working tree without staging or committing them.
History and revert outside a git repo exit 1.

## Keeping `updated` honest

```sh
mkdir -p .sstack/wiki
printf -- '---\nsummary: How deploys run\n---\n\nShip it.\n' > .sstack/wiki/deploy.md
sstack-wiki lint   # exit 1
sstack-wiki stamp deploy
git add .sstack/wiki
git commit -qm "wiki: deploy"
printf 'Roll back with the previous tag.\n' >> .sstack/wiki/deploy.md
sstack-wiki lint   # exit 1
sstack-wiki stamp deploy
sstack-wiki lint
```

```text
# expect
ERROR deploy.md: no updated; run sstack-wiki stamp deploy
stamped deploy.md updated=…
ERROR deploy.md: changed since HEAD but updated is still …; re-check it and run sstack-wiki stamp deploy
stamped deploy.md updated=…
lint: 0 errors, 1 warnings
```

## History and revert

```sh
mkdir -p .sstack/wiki
printf -- '---\nsummary: How deploys run\n---\n\nv1\n' > .sstack/wiki/deploy.md
sstack-wiki stamp deploy
git add .sstack/wiki
git commit -qm "wiki: deploy v1"
printf -- '---\nsummary: How deploys run\n---\n\nv2\n' > .sstack/wiki/deploy.md
sstack-wiki stamp deploy
git add .sstack/wiki
git commit -qm "wiki: deploy v2"
sstack-wiki history deploy
sstack-wiki revert deploy
sstack-wiki revert deploy   # exit 1
```

```text
# expect
… … updated=…
… … updated=…
restored deploy.md from … (updated=…)
```

## Global wiki history

The global wiki is its own local git repo, created on the first sstack write. Every lessons write,
global index or revert, and `sstack-memory promote --wiki global` commits the whole folder, including
hand edits. There is no remote or push. A failed commit only warns. Use `history` and
`revert --commit` with `--scope global`.

```sh
sstack-config sync >/dev/null
sstack-lessons add --scope global "Prefer small PRs"
git -C "$HOME/.sstack/wiki" log --format=%s
```

```text
# expect
sstack: lessons.md
```

## In CI

Fetch full history for merge-base and stamps:

```yaml
- uses: actions/checkout@v4
  with:
    fetch-depth: 0
- run: sstack-wiki lint --base origin/main --strict
```

On upgrade, run `sstack-wiki stamp --all` once per repo.

`index` with no wiki folder exits 1. `lint` with no wiki folder prints `lint: no wiki at <dir>` and
exits 0.

## Committed or local only

`setup` asks whether to commit the wiki. Committed (recommended) writes nothing extra: the pages
are ordinary files in `.sstack/wiki/`. Local only adds `.sstack/wiki/` to `.git/info/exclude` (or
`.gitignore` if you prefer). `.git/info/exclude` is shared by every worktree of the repo, so a local
only wiki is hidden in all of them, and worktrees read the primary checkout's pages. The
"changed but `updated` is still" check, `history` and `revert` need committed wiki pages; lint enforces `updated` only after the repo has
a commit.

## Lessons inside the wiki

Lessons live in the wiki as `lessons.md` (`.sstack/wiki/lessons.md` and `~/.sstack/wiki/lessons.md`).
An old `.sstack/lessons.md` is still read until the next write, which moves it into the wiki with
every line kept. When both files exist the wiki copy wins and lint warns. `lessons.md` is one rule
per line, managed by `sstack-lessons`, so lint skips its frontmatter, size and orphan checks.

## Who reads it

The router reads both `index.md` files at the start of a task and opens a page only when the task
needs it. Dispatched children get the index paths in their brief. `sstack-dispatch` also adds every
repo page whose `paths` match the files the child was given to the brief's "Skills to use" list, the same
way as a `[practices]` doc, with a stale note when the page is stale. So there is no need to list
wiki pages in `[practices]`. `how` and `why` start from the pages that cover their subject.

## Who writes it

The `wiki` skill says when a page is worth writing and what belongs in it. These skills use it:

- `setup` seeds a few pages for a new or existing repo.
- `work` adds or updates pages in its `pr` step for what the run learned, and refreshes stale pages
  whose `paths` the run changed. Children don't write pages; they flag findings in their report.
- `reflect` writes descriptive findings as pages, and so does "remember how X works".
- `how` and `why` offer to save an answer the code alone doesn't show.

Writes are direct, with no pending queue: edit the page, run `sstack-wiki stamp` and then `lint`.

## How to change this

The code is `lib/sstack_wiki.py` (page model, index, lint, CLI) and its wrapper `bin/sstack-wiki`.
The tests are `tests/test_wiki.py`. The dashboard endpoints are in `lib/sstack_ui.py` and their
contract in [docs/spec/ui.md](../spec/ui.md).
