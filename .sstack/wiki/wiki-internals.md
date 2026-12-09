---
summary: How sstack_wiki, sstack_lessons and the dashboard share the wiki folder, and why lessons resolve differently
paths: lib/sstack_wiki.py, lib/sstack_lessons.py, lib/sstack_skills.py, lib/sstack_ui.py, lib/sstack_doctor.py, ui/pages/wiki.js
updated: c5b2254
---
# Wiki internals

- `lib/sstack_wiki.py` owns page parsing, links, the index, lint and the git staleness helpers
  (`stale`, `changed_since`). `sstack_lessons` imports those helpers; `sstack_wiki` never imports
  lessons, so there is no cycle.
- `lessons.md` is a node in the graph but not a normal page: fixed summary, no frontmatter, and lint
  skips its size, frontmatter and orphan checks. `sstack-lessons` owns its format.
- Lessons resolve with `repo_file(root, "wiki/lessons.md")` (the primary checkout), not `wiki_dir`.
  `wiki_dir` prefers a worktree's own wiki once it holds a page, and lessons auto-captured in a
  throwaway worktree would be deleted with it.
- The old `.sstack/lessons.md` moves on the next write: write the new file, then unlink the old one;
  an existing new file is never overwritten.
- `index.md` is generated and never a node. Lint ERRORs when the index lines differ, but only WARNs
  when just the ` [stale]` markers differ, because any commit touching a page's `paths` would
  otherwise fail lint.

## Versioning (`updated`, stamp, history, revert)

- `updated` is the code commit a page was checked against: HEAD *before* the doc commit, so a page
  can never name its own commit. Lint's "changed but updated is still X" check compares the page,
  minus its `updated` row, with its blob at HEAD (or `merge-base HEAD <base>` with `--base`); a page
  absent there is skipped. All of it is skipped outside git and before the first commit.
- An `updated` sha the repo can't resolve (squash, rebase, shallow clone) is stale only for the wiki:
  `stale_names` adds that case itself. `stale()` is untouched because lessons share it, and an
  unresolvable lesson `commit` must stay "not stale".
- Every frontmatter reader goes through one parser (`frontmatter`, keys stripped, last row wins), and
  `set_updated` leaves exactly one `updated` row, so stamp, lint, history and revert agree on
  indented or duplicated rows.
- `_git` sets `GIT_LITERAL_PATHSPECS=1` (a page `guide[12].md` would otherwise match `guide1.md`)
  and drops inherited `GIT_DIR`/`GIT_WORK_TREE`. `revert` writes the working tree only
  (`git restore --worktree`), never the index; it refuses when `hash-object` of the file differs from
  HEAD's blob, because `status` hides untracked, ignored and assume-unchanged edits. It also refuses a
  symlinked `index.md` before touching the page.
- The global wiki is its own git repo, committed by `commit_global` after every sstack write
  (lessons, `index`/`revert --scope global`, memory promote). `own_repo` requires a real `.git`
  directory whose top level and git dir are the wiki itself, so a dotfiles repo above `~/.sstack`, an
  empty `.git` or a `--separate-git-dir` gitfile is never written to. Failure only warns; it never
  fails the write. `git_root` returns None when git is missing, so global writes still work.

- `sstack_skills.wiki_pages` turns page `paths` into `[practices]`-style read links for dispatched
  children, so pages never need listing in `.sstack/project.toml`. Only repo pages: global pages'
  `paths` would name files of no repo in particular.

The dashboard reads the same folder; see [dashboard-file-safety](dashboard-file-safety.md).
`sstack-memory recall` and `promote` read and write pages through this module too; see [memory](memory.md).
