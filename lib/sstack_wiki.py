"""The sstack wiki: flat, linked Markdown pages in `<repo>/.sstack/wiki/` and `~/.sstack/wiki/`, a
generated `index.md`, backlinks and lint (docs/guide/wiki.md). Also owns the git staleness helpers
`sstack_lessons` uses; this module never imports lessons."""
import argparse
import fnmatch
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from sstack_config import _primary, git_root, home_dir

SHA = re.compile(r"[0-9a-f]{4,40}", re.I)


class WikiError(Exception):
    pass


def _git(cwd: Path, *args, timeout=30):
    env = os.environ.copy()
    env["GIT_LITERAL_PATHSPECS"] = "1"  # a page named guide[12].md must never match guide1.md
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR", "GIT_PREFIX"):
        env.pop(key, None)
    try:
        return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, env=env, timeout=timeout)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None


def resolves(root, sha):
    r = _git(root, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}")
    return r is not None and r.returncode == 0


def _front(text):
    rows = text.splitlines()
    if rows and rows[0] == "---" and "---" in rows[1:]:
        return 0, rows.index("---", 1)
    return None


def front_row(row):
    key, sep, value = row.partition(": ")
    return (key.strip(), value.strip()) if sep else (None, None)


def frontmatter(text):
    span = _front(text)
    meta = {}
    if span:
        for row in text.splitlines()[1:span[1]]:
            key, value = front_row(row)
            if key is not None:
                meta[key] = value
    return meta


def is_updated(row):
    return front_row(row)[0] == "updated"


def without_updated(text):
    rows = text.replace("\r\n", "\n").splitlines(keepends=True)
    span = _front(text)
    if span:
        rows = [row for i, row in enumerate(rows) if not (span[0] < i < span[1] and is_updated(row))]
    return "".join(rows)


def set_updated(text, sha):
    nl = "\r\n" if "\r\n" in text else "\n"
    rows = text.splitlines(keepends=True)
    span = _front(text)
    if not span:
        return f"---{nl}updated: {sha}{nl}---{nl}{nl}" + text
    hits = [i for i in range(1, span[1]) if is_updated(rows[i])]
    if not hits:
        rows.insert(span[1], f"updated: {sha}{nl}")
        return "".join(rows)
    rows[hits[0]] = f"updated: {sha}{nl}"
    for i in reversed(hits[1:]):  # frontmatter() reads the last row: leave exactly one
        del rows[i]
    return "".join(rows)


def own_repo(d) -> bool:
    """`d` holds its own git work tree: a `.git` directory whose top level is `d` itself, never a repo above it."""
    if not (d / ".git").is_dir() or (d / ".git").is_symlink():
        return False  # a gitfile (--separate-git-dir, worktree) keeps the history outside the wiki
    top = _git(d, "rev-parse", "--show-toplevel")
    gitdir = _git(d, "rev-parse", "--absolute-git-dir")
    return bool(top and top.returncode == 0 and top.stdout.strip() and gitdir and gitdir.returncode == 0
                and Path(top.stdout.strip()).resolve() == d.resolve()
                and Path(gitdir.stdout.strip()).resolve() == (d / ".git").resolve())


def page_repo(scope, d):
    return git_root(d) if scope == "repo" else d if own_repo(d) else None


def page_arg(d, arg):
    name = arg[:-3] if arg.endswith(".md") else arg
    path = d / f"{name}.md"
    if not name or name.startswith("-") or ".." in name or "/" in name or "\\" in name or ":" in name or name.lower() == "index" or path.is_symlink():
        raise WikiError(f"invalid page name {arg}")
    return name, path


def git_rel(path: Path, repo: Path) -> str:
    """The path git tracks a page under. The page's directory is resolved, so a wiki reached through a
    .sstack/wiki symlink (to docs/wiki, say) names docs/wiki/<page>.md; the page itself is not followed."""
    return (path.parent.resolve() / path.name).relative_to(repo.resolve()).as_posix()


def wiki_dir(scope: str, root: Path | None) -> Path:
    """global: home_dir()/wiki. repo: this checkout's wiki when it holds a page, else the primary's
    when the primary has .sstack/, else this checkout's."""
    if scope == "global":
        return home_dir() / "wiki"
    r = root or Path.cwd()
    own = r / ".sstack" / "wiki"
    if own.is_dir() and any(own.glob("*.md")):
        return own
    p = _primary(r)
    if p != r and (p / ".sstack").is_dir():
        return p / ".sstack" / "wiki"
    return own


def legacy_lessons(scope: str, d: Path) -> Path:
    """Where lessons lived before they moved into the wiki."""
    return Path.home() / ".sstack" / "lessons.md" if scope == "global" else d.parent / "lessons.md"


def match_any(f: str, pats: list[str]) -> bool:
    return any(fnmatch.fnmatch(f, p) for p in pats)  # `*` crosses `/`, as in sstack_route


def head_commit(root: Path | None) -> str | None:
    """The short sha a lesson learned now would be pinned to; None outside a repo or before HEAD."""
    if root is None:
        return None
    r = subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    return (r.stdout.strip() or None) if r.returncode == 0 else None


def changed_since(root: Path | None, commit: str) -> list[str] | None:
    """Files changed between `commit` and HEAD, or None when that commit is unknown."""
    if root is None:
        return None
    r = subprocess.run(["git", "-C", str(root), "diff", "--name-only", "-z", f"{commit}..HEAD"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")  # -z: literal names, no quoting of non-ASCII
    return [f for f in r.stdout.split("\0") if f] if r.returncode == 0 else None


def stale(globs: list[str], commit: str | None, root: Path | None, _seen: dict | None = None) -> bool:
    """Pinned to paths, checked at a commit, and those paths changed since. Unknown commit (or no
    commit) is not stale: the code cannot contradict what we never saw."""
    if not globs or not commit:
        return False
    seen = {} if _seen is None else _seen
    if commit not in seen:
        seen[commit] = changed_since(root, commit)
    return bool(seen[commit]) and any(match_any(f, globs) for f in seen[commit])


LESSONS_SUMMARY = "Imperative rules agents follow, one per line (managed by sstack-lessons)"
_FENCE = re.compile(r"```.*?```", re.S)  # same as tests/test_skills.py::strip_code
_SPAN = re.compile(r"`[^`\n]*`")
_LINK = re.compile(r"\]\(([^)\s]+)\)")
_URL = re.compile(r"^[a-z][a-z0-9+.-]*:")


@dataclass
class Page:
    name: str
    path: Path
    summary: str
    paths: list[str]
    updated: str | None
    has_meta: bool
    lines: int
    text: str
    links: list[str] = field(default_factory=list)  # edges: page names
    problems: list[tuple[str, str]] = field(default_factory=list)  # (raw target, "broken"|"cross-scope")

    @property
    def lessons(self) -> bool:
        return self.name == "lessons"


def parse_page(path: Path) -> Page:
    """Frontmatter is `---` on line 1 up to the next `---` line, `key: value` per line. lessons.md
    has a fixed summary and its frontmatter is never parsed."""
    text = path.read_text(encoding="utf-8")
    rows = text.splitlines()
    page = Page(path.stem, path, "", [], None, False, len(rows), text)
    if page.lessons:
        page.summary = LESSONS_SUMMARY
        return page
    if _front(text):
        meta = frontmatter(text)
        page.has_meta = True
        page.summary = meta.get("summary", "")
        # ponytail: ", " separates globs (as lessons' path_globs) so `[a,b]` survives
        page.paths = [g.strip() for g in meta.get("paths", "").split(", ") if g.strip()]
        page.updated = meta.get("updated") or None
    return page


def link_targets(text: str) -> list[str]:
    """Raw `.md` link targets outside code, minus URLs and pure #fragments."""
    out = []
    for target in _LINK.findall(_SPAN.sub("", _FENCE.sub("", text))):
        if _URL.match(target) or target.startswith("#"):
            continue
        if re.split(r"[#?]", target, maxsplit=1)[0].endswith(".md"):
            out.append(target)
    return out


def _cross_scope(t: Path) -> bool:
    parts = t.parts
    in_home = t.is_relative_to(Path(os.path.normpath(home_dir() / "wiki")))
    return in_home or any(parts[i:i + 2] == (".sstack", "wiki") for i in range(len(parts) - 1))


def load(d: Path) -> dict[str, Page]:
    """Every page in `d` by name (sorted), with links and problems classified lexically: no resolve(),
    so a symlink inside the wiki is judged by where its link text points."""
    d = Path(os.path.normpath(d))
    # a symlinked page is skipped: its text lives outside the wiki
    pages = {p.stem: parse_page(p) for p in sorted(d.glob("*.md")) if p.name != "index.md" and not p.is_symlink() and p.is_file()}
    for page in pages.values():
        for raw in link_targets(page.text):
            path = re.split(r"[#?]", raw, maxsplit=1)[0]
            t = Path(os.path.normpath(d / os.path.expanduser(path)))
            if t.parent == d and t.stem in pages:
                if t.stem != page.name and t.stem not in page.links:
                    page.links.append(t.stem)
                continue
            if t == d / "index.md":
                continue
            kind = "broken" if t.is_relative_to(d) else "cross-scope" if _cross_scope(t) else None
            if kind and (raw, kind) not in page.problems:
                page.problems.append((raw, kind))
    return pages


def backlinks(pages: dict[str, Page]) -> dict[str, list[str]]:
    """Page name -> sorted names of the pages linking to it."""
    out: dict[str, list[str]] = {n: [] for n in pages}
    for page in pages.values():
        for target in page.links:
            out[target].append(page.name)
    return {n: sorted(v) for n, v in out.items()}


INDEX_HEAD = ("# Wiki index\n\n"
              "<!-- generated by sstack-wiki index from page summaries; edit the pages, not this file -->\n\n")
_STALE = re.compile(r" \[stale\]$", re.M)
MAX_SUMMARY, MAX_LINES = 120, 150


def stale_names(pages: dict[str, Page], root: Path | None) -> set[str]:
    """Pages whose `paths` changed since `updated`. Global callers pass root=None: never stale."""
    seen: dict = {}
    resolved = {}
    result = set()
    for n, p in pages.items():
        if root and p.updated and SHA.fullmatch(p.updated):
            if p.updated not in resolved:
                resolved[p.updated] = resolves(root, p.updated)
            if not resolved[p.updated]:
                result.add(n)
        if stale(p.paths, p.updated, root, seen):
            result.add(n)
    return result


def write_index(d, sroot):
    if (d / "index.md").is_symlink():
        raise WikiError(f"{d}/index.md is a symlink; refusing to write through it")
    pages = load(d)
    stale_set = stale_names(pages, sroot)
    (d / "index.md").write_text(render_index(pages, stale_set), encoding="utf-8")
    return f"wrote {d}/index.md ({len(pages)} pages, {len(stale_set)} stale)"


def render_index(pages: dict[str, Page], stale: set[str]) -> str:
    return INDEX_HEAD + "".join(
        f"- [{n}]({n}.md) — {p.summary or '(no summary)'}{' [stale]' if n in stale else ''}\n"
        for n, p in sorted(pages.items()))


def lint(d: Path, scope: str, root: Path | None, strict=False, base=None) -> tuple[list[str], list[str]]:
    """(errors, warnings), each `<file>: <msg>` without the ERROR/WARN prefix; nothing when `d` is missing."""
    if not d.is_dir():
        return [], []
    pages = load(d)
    errors, warnings = [], []
    for p in pages.values():
        errors += [f"{p.name}.md: {kind} link {raw}" for raw, kind in p.problems]
    if scope == "repo" and root and head_commit(root):
        ref = "HEAD"
        label = "HEAD"
        if base:
            result = _git(root, "merge-base", "HEAD", base)
            if result is None or result.returncode:
                raise WikiError(f"no merge-base of HEAD and {base}; fetch it (CI: fetch-depth: 0)")
            ref, label = result.stdout.strip(), f"merge-base with {base}"
        repo = page_repo(scope, d)
        stale_set = stale_names(pages, root)
        for p in pages.values():
            if p.lessons:
                continue
            f = f"{p.name}.md"
            tip = f"run sstack-wiki stamp {p.name}"
            if not p.updated:
                errors.append(f"{f}: no updated; {tip}")
                continue
            if not SHA.fullmatch(p.updated):
                errors.append(f'{f}: updated "{p.updated}" is not a commit sha; {tip}')
            elif not resolves(root, p.updated):
                (errors if strict else warnings).append(f"{f}: updated {p.updated} is not in this repo (squashed, rebased or shallow clone); re-check it and {tip}")
            elif p.name in stale_set:
                (errors if strict else warnings).append(f"{f}: stale: files under paths changed since {p.updated}; re-check it and {tip}")
            if repo:
                rel = git_rel(p.path, repo)
                old = _git(repo, "show", f"{ref}:{rel}")
                if old and old.returncode == 0:
                    old_updated = frontmatter(old.stdout).get("updated") or None
                    if old_updated == p.updated and without_updated(old.stdout) != without_updated(p.text):
                        errors.append(f"{f}: changed since {label} but updated is still {p.updated}; re-check it and {tip}")
    index = d / "index.md"
    want = render_index(pages, stale_names(pages, root if scope == "repo" else None))
    if index.is_file():
        have = index.read_text(encoding="utf-8")
        if _STALE.sub("", have) != _STALE.sub("", want):
            errors.append("index.md: out of sync; run sstack-wiki index")
        elif have != want:
            warnings.append("index.md: stale markers out of date; run sstack-wiki index")
    elif pages:
        errors.append("index.md: out of sync; run sstack-wiki index")
    back = backlinks(pages)
    for p in pages.values():
        if p.lessons:
            continue  # one rule per line, managed by sstack-lessons: no frontmatter, size or orphan checks
        f = f"{p.name}.md"
        if not back[p.name]:
            warnings.append(f"{f}: orphan (no page links here)")
        if len(p.summary) > MAX_SUMMARY:
            warnings.append(f"{f}: summary is {len(p.summary)} chars (max {MAX_SUMMARY})")
        if p.lines > MAX_LINES:
            warnings.append(f"{f}: {p.lines} lines (max {MAX_LINES})")
        if not p.summary:
            warnings.append(f"{f}: no frontmatter summary")
    old = legacy_lessons(scope, d)
    if "lessons" in pages and old.exists():
        warnings.append(f"lessons.md: old lessons file {old} also exists; the wiki copy wins")
    return errors, warnings


def stamp(d, scope, root, args, all_pages, force):
    if scope != "repo":
        raise WikiError("stamp is repo scope only (global pages need no updated)")
    if (d / "index.md").is_symlink():
        raise WikiError(f"{d}/index.md is a symlink; refusing to write through it")
    sha = head_commit(root)
    if not root or not sha:
        raise WikiError("stamp needs a git repo with a commit")
    if bool(args) == bool(all_pages):
        raise WikiError("name pages or pass --all")
    pages = load(d)
    if all_pages:
        stale_set = stale_names(pages, root)
        selected = [p for p in pages.values() if not p.lessons and (not p.updated or not SHA.fullmatch(p.updated) or p.name in stale_set)]
    else:
        selected = []
        for arg in args:
            name, path = page_arg(d, arg)
            if name == "lessons":
                raise WikiError("lessons.md is managed by sstack-lessons; not stamped")
            if name not in pages:
                raise WikiError(f"no page {arg} in {d}")
            selected.append(pages[name])
    if not selected:
        print("stamp: nothing to stamp")
        return
    if not force:
        result = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
        if result is None or result.returncode:
            raise WikiError("could not check uncommitted changes")
        entries = result.stdout.split("\0")
        dirty = []
        i = 0
        while i < len(entries) and entries[i]:
            entry = entries[i]
            dirty.append(entry[3:])
            if "R" in entry[:2] or "C" in entry[:2]:
                i += 1
                if i < len(entries):
                    dirty.append(entries[i])
            i += 1
        rd = d.resolve()
        wiki_rel = rd.relative_to(root.resolve()).as_posix() + "/" if rd.is_relative_to(root.resolve()) else None
        for p in selected:
            matches = [f for f in dirty if not (wiki_rel and f.startswith(wiki_rel)) and match_any(f, p.paths)]
            if matches:
                raise WikiError(f"{p.name}.md: files under its paths have uncommitted changes ({', '.join(matches)}); commit them first or pass --force")
    for p in selected:
        with p.path.open("r", encoding="utf-8", newline="") as stream:
            text = stream.read()
        with p.path.open("w", encoding="utf-8", newline="") as stream:
            stream.write(set_updated(text, sha))
        print(f"stamped {p.name}.md updated={sha}")
    print(write_index(d, root))


@dataclass
class Version:
    full: str
    short: str
    date: str
    updated: str


def versions(repo, rel):
    result = _git(repo, "log", "--format=%H %h %ad", "--date=short", "--", rel)
    if result is None or result.returncode:
        return []
    out = []
    for row in result.stdout.splitlines():
        full, short, date = row.split(" ", 2)
        blob = _git(repo, "show", f"{full}:{rel}")
        if blob is None or blob.returncode:
            continue
        updated = frontmatter(blob.stdout).get("updated") or "-"
        out.append(Version(full, short, date, updated))
    return out


def require_page_repo(scope, d):
    repo = page_repo(scope, d)
    if not repo:
        if scope != "global":
            raise WikiError(f"{d} is not in a git repo")
        if os.path.lexists(d / ".git"):
            raise WikiError(f"{d}/.git is broken or not its own repo; fix or remove it by hand")
        raise WikiError(f"{d} is not a git repo yet; the next sstack write creates it")
    return repo


def commit_global(reason):
    d = wiki_dir("global", None)
    if not d.is_dir():
        return False
    def run(*args):
        result = _git(d, *args)
        if result is None or result.returncode:
            detail = result.stderr.strip().splitlines()[0] if result and result.stderr.strip() else "git not found"
            raise WikiError(detail)
        return result
    try:
        run("--version")  # "git not found" before any repo question
        if not (d / ".git").exists() and not (d / ".git").is_symlink():
            run("init", "-q")
        if not own_repo(d):
            raise WikiError("wiki is not its own git work tree")
        run("add", "-A")
        diff = _git(d, "diff", "--cached", "--quiet")
        if diff is None or diff.returncode not in (0, 1):
            detail = diff.stderr.strip().splitlines()[0] if diff and diff.stderr.strip() else "git not found"
            raise WikiError(detail)
        if diff.returncode == 0:
            return True
        identities = [_git(d, "config", "--get", key) for key in ("user.name", "user.email")]
        ident = [] if all(v and v.returncode == 0 and v.stdout.strip() for v in identities) else ["-c", "user.name=sstack", "-c", "user.email=sstack@localhost"]
        run(*ident, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", f"sstack: {reason}")
        return True
    except (WikiError, OSError) as e:
        print(f"sstack: warning: could not commit the global wiki ({e}); the next write will", file=sys.stderr)
        return False


def revert(d, scope, sroot, arg, target, commit):
    name, path = page_arg(d, arg)
    if (d / "index.md").is_symlink():  # checked before the page changes, not after
        raise WikiError(f"{d}/index.md is a symlink; refusing to write through it")
    repo = require_page_repo(scope, d)
    rel = git_rel(path, repo)
    status = _git(repo, "status", "--porcelain", "--untracked-files=all", "--ignored", "--", rel)
    if status is None or status.returncode or status.stdout:
        raise WikiError(f"{name}.md has uncommitted changes; commit or discard them first")
    if path.exists():  # status trusts assume-unchanged/skip-worktree bits; the bytes don't lie
        on_disk = _git(repo, "hash-object", "--", rel)
        at_head = _git(repo, "rev-parse", "--verify", "--quiet", f"HEAD:{rel}")
        if not (on_disk and at_head and on_disk.returncode == 0 and at_head.returncode == 0
                and on_disk.stdout.strip() == at_head.stdout.strip()):
            raise WikiError(f"{name}.md has uncommitted changes; commit or discard them first")
    found = versions(repo, rel)
    if target:
        if scope == "global":
            raise WikiError("--to needs repo scope; use --commit")
        if not resolves(repo, target):
            raise WikiError(f"unknown commit {target}")
        chosen = None
        for version in found:
            if SHA.fullmatch(version.updated) and resolves(repo, version.updated):
                ancestor = _git(repo, "merge-base", "--is-ancestor", version.updated, target)
                if ancestor and ancestor.returncode == 0:
                    chosen = version
                    break
        if not chosen:
            raise WikiError(f"no version of {name}.md has updated at or before {target}")
    elif commit:
        if not resolves(repo, commit):
            raise WikiError(f"unknown commit {commit}")
        blob = _git(repo, "show", f"{commit}:{rel}")
        if blob is None or blob.returncode:
            raise WikiError(f"{name}.md is not in {commit}")
        full = _git(repo, "rev-parse", f"{commit}^{{commit}}")
        short = _git(repo, "rev-parse", "--short", f"{commit}^{{commit}}")
        updated = frontmatter(blob.stdout).get("updated") or "-"
        chosen = Version(full.stdout.strip(), short.stdout.strip(), "", updated)
    else:
        at_head = _git(repo, "cat-file", "-e", f"HEAD:{rel}")
        i = 1 if at_head and at_head.returncode == 0 else 0
        if len(found) <= i:
            raise WikiError(f"no earlier version of {name}.md")
        chosen = found[i]
    result = _git(repo, "restore", f"--source={chosen.full}", "--worktree", "--", rel)
    if result is None or result.returncode:
        reason = result.stderr.strip().splitlines()[0] if result and result.stderr.strip() else "git not found"
        raise WikiError(f"checkout failed: {reason}")
    print(f"restored {name}.md from {chosen.short} (updated={chosen.updated})")
    print(write_index(d, sroot))
    if scope == "global":
        commit_global(f"revert {name}.md to {chosen.short}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sstack-wiki")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("index")
    sub.add_parser("backlinks").add_argument("page")
    lp = sub.add_parser("lint")
    lp.add_argument("--strict", action="store_true", help="treat stale pages as errors")
    lp.add_argument("--base", help="compare changes against merge-base with REF", metavar="REF")
    sp = sub.add_parser("stamp")
    sp.add_argument("pages", nargs="*")
    sp.add_argument("--all", action="store_true", help="stamp missing or stale pages")
    sp.add_argument("--force", action="store_true", help="allow dirty paths")
    sub.add_parser("history").add_argument("page")
    rp = sub.add_parser("revert")
    rp.add_argument("page")
    group = rp.add_mutually_exclusive_group()
    group.add_argument("--to", help="restore for code commit")
    group.add_argument("--commit", help="restore from document commit")
    for p in sub.choices.values():
        p.add_argument("--scope", choices=("repo", "global"), default="repo")
    a = ap.parse_args(argv)
    root = git_root(Path.cwd())
    d = wiki_dir(a.scope, root)
    sroot = root if a.scope == "repo" else None
    if a.cmd == "revert":
        try:
            revert(d, a.scope, sroot, a.page, a.to, a.commit)
        except WikiError as e:
            print(f"sstack-wiki: {e}", file=sys.stderr)
            return 1
    elif a.cmd == "history":
        try:
            name, path = page_arg(d, a.page)
            repo = require_page_repo(a.scope, d)
            found = versions(repo, git_rel(path, repo))
            if not found:
                raise WikiError(f"no committed versions of {name}.md")
            for version in found:
                print(f"{version.short} {version.date} updated={version.updated}")
        except WikiError as e:
            print(f"sstack-wiki: {e}", file=sys.stderr)
            return 1
    elif a.cmd == "stamp":
        try:
            stamp(d, a.scope, root, a.pages, a.all, a.force)
        except WikiError as e:
            print(f"sstack-wiki: {e}", file=sys.stderr)
            return 1
    elif a.cmd == "index":
        if not d.is_dir():
            print(f"sstack-wiki: no wiki at {d}", file=sys.stderr)
            return 1
        try:
            print(write_index(d, sroot))
        except WikiError as e:
            print(f"sstack-wiki: {e}", file=sys.stderr)
            return 1
        if a.scope == "global":
            commit_global("index.md")
    elif a.cmd == "backlinks":
        name = a.page[:-3] if a.page.endswith(".md") else a.page
        pages = load(d) if d.is_dir() else {}
        if name not in pages:
            print(f"sstack-wiki: no page {a.page} in {d}", file=sys.stderr)
            return 1
        for n in backlinks(pages)[name]:
            print(f"{n}.md")
    else:
        if not d.is_dir():
            print(f"lint: no wiki at {d}")
            return 0
        try:
            errors, warnings = lint(d, a.scope, sroot, strict=a.strict, base=a.base)
        except WikiError as e:
            print(f"sstack-wiki: {e}", file=sys.stderr)
            return 1
        for e in errors:
            print(f"ERROR {e}")
        for w in warnings:
            print(f"WARN {w}")
        print(f"lint: {len(errors)} errors, {len(warnings)} warnings")
        return 1 if errors else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
