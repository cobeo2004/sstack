import contextlib, io, os, shutil, subprocess, sys

from helpers import REPO, TempEnv
import sstack_wiki as W


class WikiBase(TempEnv):
    def git(self, *a, cwd=None):
        return subprocess.run(["git", "-C", str(cwd or self.root), *a],
                              capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()

    def commit(self, msg="i"):
        self.git("add", "-A")
        self.git("commit", "-qm", msg, "--allow-empty")
        return self.git("rev-parse", "--short", "HEAD")

    @property
    def d(self):
        return self.root / ".sstack/wiki"

    def page(self, name, body="", summary=None, d=None, **meta):
        fm = ""
        if summary is not None or meta:
            rows = ([f"summary: {summary}"] if summary is not None else []) + [f"{k}: {v}" for k, v in meta.items()]
            fm = "---\n" + "\n".join(rows) + "\n---\n\n"
        return self.write(d or self.d, f"{name}.md", fm + body)

    def stamped(self, name, body="", summary=None, **meta):
        sha = W.head_commit(self.root)
        if sha:
            meta["updated"] = sha
        return self.page(name, body, summary, **meta)


class WikiCore(WikiBase):
    def test_stamp_preserves_crlf_and_comparison_ignores_it(self):
        source = '---\r\nsummary: page\r\nupdated: 1234\r\n---\r\n\r\nbody\r\n'
        updated = W.set_updated(source, 'abcd')
        self.assertIn('updated: abcd\r\n', updated)
        self.assertEqual(W.without_updated(source), W.without_updated(updated.replace('\r\n', '\n')))

    def test_unresolvable_is_stale_malformed_is_not(self):
        self.commit()
        self.page("lost", summary="Lost", updated="deadbeef")
        self.page("bad", summary="Bad", updated="not-a-sha")
        self.assertEqual(W.stale_names(W.load(self.d), self.root), {"lost"})

    def test_wiki_dir_repo_and_global(self):
        self.assertEqual(W.wiki_dir("repo", self.root), self.root / ".sstack/wiki")
        self.assertEqual(W.wiki_dir("global", None), self.home / ".sstack/wiki")

    def test_global_follows_sstack_home(self):
        os.environ["SSTACK_HOME"] = str(self.home.parent / "sh")
        self.assertEqual(W.wiki_dir("global", None), self.home.parent / "sh" / "wiki")

    def test_worktree_reads_primary_wiki(self):
        self.commit()
        wt = (self.root.parent / "wt").resolve()
        self.git("worktree", "add", "-q", str(wt))
        self.page("a", "x")
        self.assertEqual(W.wiki_dir("repo", wt), self.root / ".sstack/wiki")
        self.page("x", "y", d=wt / ".sstack/wiki")
        self.assertEqual(W.wiki_dir("repo", wt), wt / ".sstack/wiki")

    def test_stale(self):
        self.write(self.root, "src/a.py", "1\n")
        s = self.commit()
        self.write(self.root, "src/a.py", "2\n")
        self.commit("c2")
        self.assertTrue(W.stale(["src/*.py"], s, self.root))
        self.assertFalse(W.stale(["docs/*"], s, self.root))
        self.assertFalse(W.stale([], s, self.root))
        self.assertFalse(W.stale(["*"], "deadbee", self.root))
        self.assertFalse(W.stale(["*"], None, self.root))


class WikiLint(WikiBase):
    def test_missing_malformed_and_unresolvable(self):
        self.commit()
        self.page("missing", summary="x")
        self.page("bad", summary="x", updated="bad-sha")
        self.page("lost", summary="x", updated="deadbeef")
        errors, warnings = W.lint(self.d, "repo", self.root)
        self.assertIn("missing.md: no updated; run sstack-wiki stamp missing", errors)
        self.assertTrue(any("not a commit sha" in e for e in errors))
        self.assertTrue(any("not in this repo" in w for w in warnings))
        errors, _ = W.lint(self.d, "repo", self.root, strict=True)
        self.assertTrue(any("not in this repo" in e for e in errors))

    def test_unbumped_edit(self):
        sha = self.commit()
        self.page("a", "old", summary="x", updated=sha)
        self.commit()
        self.page("a", "new", summary="x", updated=sha)
        errors, _ = W.lint(self.d, "repo", self.root)
        self.assertTrue(any("changed since HEAD" in e for e in errors))

    def test_base_comparison_and_new_page(self):
        sha = self.commit()
        self.page("a", "old", summary="x", updated=sha)
        self.commit("base")
        self.git("branch", "base")
        self.page("a", "new", summary="x", updated=sha)
        self.page("new", "x", summary="x", updated=sha)
        self.commit("change")
        errors, _ = W.lint(self.d, "repo", self.root, base="base")
        self.assertTrue(any("a.md: changed since merge-base with base" in e for e in errors))
        self.assertFalse(any("new.md: changed" in e for e in errors))

    def test_global_and_lessons_exempt(self):
        self.commit()
        self.page("a", "x", summary="x")
        self.page("lessons", "x")
        errors, _ = W.lint(self.d, "global", None)
        self.assertFalse(any("updated" in e for e in errors))
        errors, _ = W.lint(self.d, "repo", self.root)
        self.assertFalse(any("lessons.md: no updated" in e for e in errors))

    def test_no_head_skips_new_checks(self):
        self.page('a', 'text', summary='A')
        errors, _ = W.lint(self.d, 'repo', self.root)
        self.assertFalse(any('updated' in e for e in errors))

    def test_stale_paths_promoted_by_strict(self):
        self.write(self.root, 'src/x', 'first')
        sha = self.commit()
        self.page('a', 'x', summary='A', paths='src/*', updated=sha)
        self.write(self.root, 'src/x', 'second')
        self.commit()
        errors, warnings = W.lint(self.d, 'repo', self.root)
        self.assertTrue(any('stale: files' in w for w in warnings))
        errors, _ = W.lint(self.d, 'repo', self.root, strict=True)
        self.assertTrue(any('stale: files' in e for e in errors))


class WikiModel(WikiBase):
    def test_parse_frontmatter(self):
        p = W.parse_page(self.page("a", "body\n", summary="A thing", paths="lib/a/**, b.py", updated="3f9c2ab"))
        self.assertEqual((p.name, p.summary, p.paths, p.updated, p.has_meta),
                         ("a", "A thing", ["lib/a/**", "b.py"], "3f9c2ab", True))
        q = W.parse_page(self.page("b", "no meta\n"))
        self.assertEqual((q.summary, q.paths, q.updated, q.has_meta), ("", [], None, False))

    def test_links_skip_code_urls_and_outside(self):
        self.page("b", "x", summary="b")
        body = ("[b](b.md) `[c](c.md)`\n\n```\n[d](d.md)\n```\n\n[w](https://x/y.md) [s](b.md#sec)\n"
                "[o](../product.md) [i](index.md)\n")
        self.page("a", body, summary="a")
        a = W.load(self.d)["a"]
        self.assertEqual(a.links, ["b"])
        self.assertEqual(a.problems, [])

    def test_broken_and_cross_scope(self):
        rel = os.path.relpath(self.home / ".sstack/wiki/x.md", self.d)
        self.page("a", f"[g](gone.md) [h]({rel})\n", summary="a")
        self.assertEqual(W.load(self.d)["a"].problems, [("gone.md", "broken"), (rel, "cross-scope")])
        g = self.home / ".sstack/wiki"
        self.page("p", f"[r]({self.d / 'a.md'})\n", summary="p", d=g)
        self.assertEqual(W.load(g)["p"].problems, [(str(self.d / "a.md"), "cross-scope")])

    def test_lessons_is_a_node(self):
        self.page("auth", "x", summary="auth")
        self.write(self.d, "lessons.md", "# Lessons\n\n- [accepted] seen=1 id=L1 | see [auth](auth.md)\n")
        pages = W.load(self.d)
        self.assertEqual(pages["lessons"].summary, W.LESSONS_SUMMARY)
        self.assertEqual(pages["lessons"].links, ["auth"])
        self.assertEqual(W.backlinks(pages)["auth"], ["lessons"])

    def test_index_is_not_a_node(self):
        self.page("a", "x", summary="a")
        self.write(self.d, "index.md", "# Wiki index\n\n- [a](a.md)\n")
        self.assertNotIn("index", W.load(self.d))


INDEX_HEAD = ("# Wiki index\n\n"
              "<!-- generated by sstack-wiki index from page summaries; edit the pages, not this file -->\n\n")


class WikiCLIFixture:
    def setUp(self):
        super().setUp()
        self._cwd = os.getcwd()
        os.chdir(self.root)
        self.page("a", "See [b](b.md).\n", summary="Page a")
        self.page("b", "See [a](a.md).\n", summary="Page b")
        self.write(self.d, "lessons.md", "# Lessons\n\n- [accepted] seen=1 id=L1 | x\n")

    def tearDown(self):
        os.chdir(self._cwd)
        super().tearDown()

    def cli(self, *a):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = W.main(list(a))
        return code, out.getvalue(), err.getvalue()

    def lint(self):
        code, out, _ = self.cli("lint")
        return code, out.splitlines()


class WikiCLI(WikiCLIFixture, WikiBase):
    def test_lint_bad_base(self):
        self.commit()
        code, _, err = self.cli("lint", "--base", "missing-ref", "--strict")
        self.assertEqual(code, 1)
        self.assertIn("no merge-base of HEAD and missing-ref", err)

    def test_index_exact_text(self):
        code, out, _ = self.cli("index")
        self.assertEqual(code, 0)
        self.assertEqual(out, f"wrote {self.d}/index.md (3 pages, 0 stale)\n")
        self.assertEqual((self.d / "index.md").read_text(encoding="utf-8"), INDEX_HEAD +
                         "- [a](a.md) — Page a\n- [b](b.md) — Page b\n"
                         f"- [lessons](lessons.md) — {W.LESSONS_SUMMARY}\n")

    def test_index_empty_wiki(self):
        for p in self.d.glob("*.md"):
            p.unlink()
        self.cli("index")
        self.assertEqual((self.d / "index.md").read_text(encoding="utf-8"), INDEX_HEAD)

    def test_index_marks_stale(self):
        self.write(self.root, "src/a.py", "1\n")
        sha = self.commit()
        self.page("s", "x\n", summary="Pinned", paths="src/*.py", updated=sha)
        self.write(self.root, "src/a.py", "2\n")
        self.commit("c2")
        code, out, _ = self.cli("index")
        self.assertIn("(4 pages, 1 stale)", out)
        self.assertIn("- [s](s.md) — Pinned [stale]\n", (self.d / "index.md").read_text(encoding="utf-8"))

    def test_index_no_wiki(self):
        shutil.rmtree(self.d)
        code, _, err = self.cli("index")
        self.assertEqual(code, 1)
        self.assertIn("no wiki at", err)

    def test_backlinks(self):
        self.assertEqual(self.cli("backlinks", "b")[:2], (0, "a.md\n"))
        self.assertEqual(self.cli("backlinks", "b.md")[:2], (0, "a.md\n"))
        self.assertEqual(self.cli("backlinks", "lessons")[:2], (0, ""))
        code, _, err = self.cli("backlinks", "nope")
        self.assertEqual(code, 1)
        self.assertIn("no page nope in", err)

    def test_lint_clean(self):
        self.cli("index")
        code, lines = self.lint()
        self.assertEqual(code, 0)
        self.assertEqual(lines[-1], "lint: 0 errors, 0 warnings")

    def test_lint_no_wiki(self):
        shutil.rmtree(self.d)
        self.assertEqual(self.lint(), (0, [f"lint: no wiki at {self.d}"]))

    def test_lint_broken_link(self):
        self.page("a", "See [b](b.md) and [g](gone.md).\n", summary="Page a")
        self.cli("index")
        code, lines = self.lint()
        self.assertEqual(code, 1)
        self.assertIn("ERROR a.md: broken link gone.md", lines)

    def test_lint_index_out_of_sync(self):
        self.cli("index")
        self.page("a", "See [b](b.md).\n", summary="Changed")
        code, lines = self.lint()
        self.assertEqual(code, 1)
        self.assertIn("ERROR index.md: out of sync; run sstack-wiki index", lines)
        (self.d / "index.md").unlink()
        code, lines = self.lint()
        self.assertEqual(code, 1)
        self.assertIn("ERROR index.md: out of sync; run sstack-wiki index", lines)

    def test_lint_stale_markers_only_warn(self):
        self.write(self.root, "src/a.py", "1\n")
        sha = self.commit()
        self.page("a", "See [b](b.md).\n", summary="Page a", paths="src/*.py", updated=sha)
        self.page("b", "See [a](a.md).\n", summary="Page b", updated=sha)
        self.cli("index")
        self.write(self.root, "src/a.py", "2\n")
        self.commit("touch a pinned path")
        code, lines = self.lint()
        self.assertEqual(code, 0)
        self.assertIn("WARN index.md: stale markers out of date; run sstack-wiki index", lines)
        self.assertIn(f"WARN a.md: stale: files under paths changed since {sha}; re-check it and run sstack-wiki stamp a", lines)
        self.assertEqual(lines[-1], "lint: 0 errors, 2 warnings")

    def test_lint_cross_scope(self):
        self.page("a", "See [b](b.md) and [g](~/.sstack/wiki/git.md).\n", summary="Page a")
        self.cli("index")
        code, lines = self.lint()
        self.assertEqual(code, 1)
        self.assertIn("ERROR a.md: cross-scope link ~/.sstack/wiki/git.md", lines)

    def test_lint_warnings(self):
        self.page("c", "x\n" * 151, summary="s" * 121)
        self.page("e", "x\n")
        self.page("a", "See [b](b.md) and [e](e.md).\n", summary="Page a")
        self.cli("index")
        code, lines = self.lint()
        self.assertEqual(code, 0)
        for want in ("WARN c.md: orphan (no page links here)", "WARN c.md: summary is 121 chars (max 120)",
                     "WARN c.md: 155 lines (max 150)", "WARN e.md: no frontmatter summary"):
            self.assertIn(want, lines)

    def test_lint_skips_lessons_checks(self):
        self.write(self.d, "lessons.md", "- [pending] seen=1 id=L1 | x\n" * 200)
        self.cli("index")
        code, lines = self.lint()
        self.assertEqual(code, 0)
        self.assertEqual([l for l in lines if l.startswith("WARN lessons.md")], [])

    def test_lint_warns_two_lessons_files(self):
        self.write(self.root, ".sstack/lessons.md", "# Lessons\n")
        self.cli("index")
        _, lines = self.lint()
        self.assertIn(f"WARN lessons.md: old lessons file {self.root / '.sstack/lessons.md'} also exists; "
                      "the wiki copy wins", lines)

    def test_global_scope(self):
        sh = self.home.parent / "sh"
        os.environ["SSTACK_HOME"] = str(sh)
        self.page("g", "x\n", summary="Global", d=sh / "wiki")
        code, out, _ = self.cli("index", "--scope", "global")
        self.assertEqual(code, 0)
        self.assertIn("- [g](g.md) — Global\n", (sh / "wiki/index.md").read_text(encoding="utf-8"))

    def test_wrapper_runs(self):
        self.cli("index")
        r = subprocess.run([sys.executable, str(REPO / "bin/sstack-wiki"), "lint"], cwd=self.root, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class WikiStamp(WikiCLIFixture, WikiBase):
    def test_stamp_and_dirty_refusal(self):
        self.write(self.root, "src/x", "old")
        sha = self.commit()
        self.page("a", "x", summary="a", paths="src/*")
        self.write(self.root, "src/x", "new")
        code, _, err = self.cli("stamp", "a")
        self.assertEqual(code, 1)
        self.assertIn("uncommitted changes", err)
        code, out, _ = self.cli("stamp", "a", "--force")
        self.assertEqual(code, 0)
        self.assertIn(f"stamped a.md updated={sha}", out)
        self.assertEqual(W.parse_page(self.d / "a.md").updated, sha)

    def test_stamp_all_and_refusals(self):
        sha = self.commit()
        self.page("a", "x", summary="a", updated=sha)
        self.page("b", "y", summary="b", updated="invalid")
        self.page("new", "z")
        code, out, _ = self.cli("stamp", "--all")
        self.assertEqual(code, 0)
        self.assertNotIn("stamped a.md", out)
        self.assertIn("stamped b.md", out)
        self.assertIn("stamped new.md", out)
        for args, message in [(('lessons',), 'managed by sstack-lessons'),
                              (('../escape',), 'invalid page name'),
                              (('a', '--scope', 'global'), 'repo scope only')]:
            code, _, err = self.cli('stamp', *args)
            self.assertEqual(code, 1)
            self.assertIn(message, err)

    def test_no_frontmatter_and_no_head(self):
        self.page('plain', 'body')
        code, _, err = self.cli('stamp', 'plain')
        self.assertEqual(code, 1)
        self.assertIn('needs a git repo with a commit', err)
        sha = self.commit()
        self.assertEqual(self.cli('stamp', 'plain')[0], 0)
        self.assertTrue((self.d / 'plain.md').read_text(encoding='utf-8').startswith(f'---\nupdated: {sha}\n---\n\n'))

    def test_stamp_is_all_or_nothing(self):
        self.write(self.root, 'src/a', 'old')
        self.commit()
        self.page('a', 'body', summary='A')
        self.page('b', 'body', summary='B', paths='src/*')
        self.write(self.root, 'src/a', 'new')
        before = (self.d / 'a.md').read_text(encoding='utf-8')
        self.assertEqual(self.cli('stamp', 'a', 'b')[0], 1)
        self.assertEqual((self.d / 'a.md').read_text(encoding='utf-8'), before)


class _SymlinkedWiki:
    """.sstack/wiki is a symlink to docs/wiki, as in a repo that keeps its wiki with its docs."""

    def setUp(self):
        super().setUp()
        (self.root / "docs/wiki").mkdir(parents=True)
        (self.root / ".sstack").mkdir(exist_ok=True)
        os.symlink("../docs/wiki", self.root / ".sstack/wiki")


class WikiSymlinked(WikiCLIFixture, _SymlinkedWiki, WikiBase):
    def test_history_sees_versions(self):
        self.commit()
        self.cli("stamp", "a")
        first = self.commit("first")
        code, out, _ = self.cli("history", "a")
        self.assertEqual(code, 0)
        self.assertTrue(any(line.startswith(first) for line in out.splitlines()), out)

    def test_unbumped_edit_is_an_error(self):
        sha = self.commit()
        self.page("a", "old", summary="x", updated=sha)
        self.commit()
        self.page("a", "new", summary="x", updated=sha)
        errors, _ = W.lint(W.wiki_dir("repo", self.root), "repo", self.root)
        self.assertTrue(any("changed since HEAD" in e for e in errors), errors)


class WikiHistory(WikiCLIFixture, WikiBase):
    def test_lists_versions_newest_first(self):
        self.commit()
        self.cli("stamp", "a")
        first = self.commit("first")
        self.page("a", "new", summary="new")
        second = self.commit("second")
        code, out, _ = self.cli("history", "a")
        self.assertEqual(code, 0)
        self.assertTrue(out.splitlines()[0].startswith(second))
        self.assertTrue(any(line.startswith(first) for line in out.splitlines()))

    def test_global_history(self):
        d = self.home / '.sstack/wiki'
        self.page('g', 'first', summary='global', d=d)
        self.cli('index', '--scope', 'global')
        self.page('g', 'second', summary='global', d=d)
        self.cli('index', '--scope', 'global')
        code, out, _ = self.cli('history', 'g', '--scope', 'global')
        self.assertEqual(code, 0)
        self.assertEqual(len(out.splitlines()), 2)
        self.assertTrue(all('updated=-' in line for line in out.splitlines()))

    def test_global_history_needs_own_repo(self):
        d = self.home / '.sstack/wiki'
        self.page('g', 'text', summary='global', d=d)
        code, _, err = self.cli('history', 'g', '--scope', 'global')
        self.assertEqual(code, 1)
        self.assertIn('not a git repo yet', err)


class WikiRevert(WikiCLIFixture, WikiBase):
    def test_default_previous_and_dirty_refusal(self):
        self.commit()
        self.cli("stamp", "a")
        self.commit("v1")
        self.page("a", "new", summary="Page a")
        self.cli("stamp", "a")
        self.commit("v2")
        code, out, _ = self.cli("revert", "a")
        self.assertEqual(code, 0)
        self.assertIn("restored a.md", out)
        self.assertIn("See [b]", (self.d / "a.md").read_text(encoding="utf-8"))
        code, _, err = self.cli("revert", "a")
        self.assertEqual(code, 1)
        self.assertIn("uncommitted changes", err)

    def test_to_and_commit(self):
        code_sha = self.commit('code')
        self.cli('stamp', 'a')
        doc_sha = self.commit('doc1')
        self.page('a', 'second', summary='Page a')
        self.cli('stamp', 'a')
        self.commit('doc2')
        code, out, _ = self.cli('revert', 'a', '--to', code_sha)
        self.assertEqual(code, 0)
        self.assertIn(f'from {doc_sha}', out)
        self.git('reset', '--hard', '-q', 'HEAD')
        code, _, _ = self.cli('revert', 'a', '--commit', doc_sha)
        self.assertEqual(code, 0)
        self.assertIn('See [b]', (self.d / 'a.md').read_text(encoding='utf-8'))

    def test_global_revert_commits(self):
        d = self.home / '.sstack/wiki'
        self.page('g', 'first', summary='global', d=d)
        self.cli('index', '--scope', 'global')
        self.page('g', 'second', summary='global', d=d)
        self.cli('index', '--scope', 'global')
        code, _, err = self.cli('revert', 'g', '--to', 'HEAD', '--scope', 'global')
        self.assertEqual(code, 1)
        self.assertIn('--to needs repo scope', err)
        self.assertEqual(self.cli('revert', 'g', '--scope', 'global')[0], 0)
        self.assertIn('first', (d / 'g.md').read_text(encoding='utf-8'))
        self.assertTrue(self.git('log', '-1', '--format=%s', cwd=d).startswith('sstack: revert g.md to '))

    def test_bad_name_symlink_and_exact_match(self):
        sha = self.commit()
        self.cli('stamp', 'a')
        self.commit()
        code, _, err = self.cli('revert', '../escape')
        self.assertEqual(code, 1)
        self.assertIn('invalid page name', err)
        try:
            (self.d / 'linked.md').symlink_to(self.d / 'a.md')
        except OSError:
            self.skipTest('symlinks unavailable')
        code, _, err = self.cli('revert', 'linked')
        self.assertEqual(code, 1)
        self.assertIn('invalid page name', err)
        code, _, err = self.cli('revert', 'a', '--to', sha)
        self.assertEqual(code, 0, err)

    def test_refuses_when_no_ancestor_version(self):
        old = self.commit('old')
        self.commit('code')
        self.cli('stamp', 'a')
        self.commit('page')
        code, _, err = self.cli('revert', 'a', '--to', old)
        self.assertEqual(code, 1)
        self.assertIn('no version of a.md has updated at or before', err)

    def test_revert_changes_only_page_and_index(self):
        self.commit()
        self.cli('stamp', 'a')
        self.commit('first')
        self.page('a', 'second', summary='Changed')
        self.cli('stamp', 'a')
        self.commit('second')
        self.assertEqual(self.cli('revert', 'a')[0], 0)
        paths = set(self.git('diff', '--name-only').splitlines())
        paths.update(self.git('ls-files', '--others', '--exclude-standard').splitlines())
        self.assertEqual(paths, {'.sstack/wiki/a.md', '.sstack/wiki/index.md'})


class WikiGlobalRepo(WikiCLIFixture, WikiBase):
    def test_index_global_inits_and_commits(self):
        d = self.home / ".sstack/wiki"
        self.page("g", "x", summary="g", d=d)
        self.assertEqual(self.cli("index", "--scope", "global")[0], 0)
        self.assertTrue((d / ".git").is_dir())
        self.assertEqual(self.git("log", "-1", "--format=%s", cwd=d), "sstack: index.md")
        before = self.git('rev-parse', 'HEAD', cwd=d)
        self.assertEqual(self.cli('index', '--scope', 'global')[0], 0)
        self.assertEqual(self.git('rev-parse', 'HEAD', cwd=d), before)

    def test_failed_commit_keeps_write_and_later_recovers(self):
        import sstack_lessons as lessons
        d = self.home / '.sstack/wiki'
        lessons.add(d / 'lessons.md', 'first', None)
        (d / '.git/index.lock').write_text('', encoding='utf-8')
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            lessons.add(d / 'lessons.md', 'second', None)
        self.assertIn('could not commit the global wiki', err.getvalue())
        self.assertIn('second', (d / 'lessons.md').read_text(encoding='utf-8'))
        (d / '.git/index.lock').unlink()
        lessons.add(d / 'lessons.md', 'third', None)
        self.assertIn('second', self.git('show', 'HEAD:lessons.md', cwd=d))

    def test_git_dir_environment_does_not_redirect_commit(self):
        from unittest import mock
        self.commit()
        before = self.git('rev-parse', 'HEAD')
        d = self.home / '.sstack/wiki'
        self.page('g', 'content', summary='global', d=d)
        with mock.patch.dict(os.environ, {'GIT_DIR': str(self.root / '.git')}):
            self.assertEqual(self.cli('index', '--scope', 'global')[0], 0)
        self.assertEqual(self.git('rev-parse', 'HEAD'), before)
        self.assertIn('content', self.git('show', 'HEAD:g.md', cwd=d))

    def test_missing_git_warns(self):
        from unittest import mock
        d = self.home / '.sstack/wiki'
        d.mkdir(parents=True)
        err = io.StringIO()
        with mock.patch.object(W.subprocess, 'run', side_effect=FileNotFoundError), contextlib.redirect_stderr(err):
            self.assertFalse(W.commit_global('test'))
        self.assertIn('git not found', err.getvalue())

    def test_global_repo_ignores_parent_and_supplies_identity(self):
        from unittest import mock
        self.git('init', '-q', cwd=self.home)
        d = self.home / '.sstack/wiki'
        self.page('g', 'text', summary='global', d=d)
        keys = ('GIT_AUTHOR_NAME', 'GIT_AUTHOR_EMAIL', 'GIT_COMMITTER_NAME', 'GIT_COMMITTER_EMAIL')
        env = {k: v for k, v in os.environ.items() if k not in keys}
        env['GIT_CONFIG_GLOBAL'] = os.devnull
        env['GIT_CONFIG_NOSYSTEM'] = '1'
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertTrue(W.commit_global('test'))
        self.assertTrue((d / '.git').is_dir())
        self.assertEqual(self.git('log', '-1', '--format=%ae', cwd=d), 'sstack@localhost')


class WikiPractices(WikiBase):
    """Repo pages whose `paths` match a child's --files reach its brief like [practices] docs."""

    def test_pages_matching_files_resolve_as_read_links(self):
        import sstack_skills as S
        self.page("auth", "a", summary="Auth", paths="lib/auth/**")
        self.page("ui", "u", summary="UI", paths="ui/**")
        self.page("loose", "l", summary="No paths")
        cfg = {"project": {"practices": {"lib/**": [".sstack/wiki/auth.md"]}}}
        found, _ = S.resolve(cfg, self.root, "implement", None, ["lib/auth/s.py"], [])
        auth = str(self.d / "auth.md")
        self.assertEqual([link for _, link in found], [auth])  # once, though [practices] names it too
        found, _ = S.resolve({}, self.root, "implement", None, ["lib/auth/s.py"], [])
        self.assertEqual(found, [(auth, auth)])
        self.assertIn(f"- read: {auth}", S.section(found, []))
        self.assertEqual(S.resolve({}, self.root, "implement", None, ["lib/auth/s.py"], [], ["x.md"])[0],
                         [("x.md", str(self.root / "x.md"))])  # a variant's own skills: no pages added
        self.assertEqual(S.wiki_pages(self.root, ["README.md"]), [])
        cfg = {"project": {"practices": {"lib/**": [".sstack/wiki/../wiki/auth.md"]}}}
        self.assertEqual(len(S.resolve(cfg, self.root, "implement", None, ["lib/auth/s.py"], [])[0]), 1)

    def test_a_bad_page_never_fails_a_dispatch(self):
        import sstack_skills as S
        self.page("auth", "a", summary="Auth", paths="lib/**")
        (self.d / "folder.md").mkdir()  # not a page
        self.assertEqual(len(S.wiki_pages(self.root, ["lib/a.py"])), 1)
        (self.d / "bad.md").write_bytes(b"\xff")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(S.resolve({}, self.root, "implement", None, ["lib/a.py"], []), ([], []))
        self.assertIn("skipping the sstack wiki", err.getvalue())

    def test_stale_page_is_flagged(self):
        import sstack_skills as S
        self.write(self.root, "lib/a.py", "1")
        sha = self.commit()
        self.page("a", "a", summary="A", paths="lib/*", updated=sha)
        self.write(self.root, "lib/a.py", "2")
        self.commit("change")
        [(name, link)] = S.wiki_pages(self.root, ["lib/a.py"])
        self.assertEqual(link, f"{name} (stale since {sha}: trust the code)")

class ReviewRegressions(WikiCLIFixture, WikiBase):
    def test_indented_updated_is_consistent(self):
        sha = self.commit()
        self.write(self.d, 'a.md', f'---\nsummary: A\n  updated: {sha}\n---\n\nold\n')
        self.commit('page')
        text = (self.d / 'a.md').read_text(encoding='utf-8')
        self.assertEqual(W.without_updated(text), W.without_updated(W.set_updated(text, 'abcd')))
        self.assertIn('updated=' + sha, self.cli('history', 'a')[1].splitlines()[0])
        self.write(self.d, 'a.md', text.replace('old', 'new'))
        self.assertTrue(any('changed since HEAD' in e for e in W.lint(self.d, 'repo', self.root)[0]))

    def test_dotted_page_and_unstaged_revert(self):
        self.commit()
        self.page('api.v2', 'first', summary='api')
        self.assertEqual(self.cli('stamp', 'api.v2')[0], 0)
        self.commit('first')
        self.page('api.v2', 'second', summary='api')
        self.commit('second')
        self.assertEqual(self.cli('revert', 'api.v2')[0], 0)
        self.assertIn('.sstack/wiki/api.v2.md', self.git('diff', '--name-only'))
        self.assertNotIn('.sstack/wiki/api.v2.md', self.git('diff', '--cached', '--name-only'))

    def test_revert_keeps_index_and_blob_bytes(self):
        self.commit()
        self.write(self.d, 'a.md', '---\nsummary: A\n---\n\nfirst\n')
        (self.d / 'a.md').write_bytes(b'---\r\nsummary: A\r\n---\r\n\r\nfirst\r\n')
        self.commit('first')
        self.page('a', 'second', summary='A')
        self.commit('second')
        self.write(self.root, 'staged.txt', 'staged')
        self.git('add', 'staged.txt')
        self.assertEqual(self.cli('revert', 'a')[0], 0)
        self.assertIn(b'first\r\n', (self.d / 'a.md').read_bytes())
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'staged.txt')
        self.assertIn('.sstack/wiki/a.md', self.git('diff', '--name-only'))

    def test_revert_ignored_untracked_content(self):
        self.commit()
        self.page('lost', 'old', summary='lost')
        self.commit('old')
        (self.d / 'lost.md').unlink()
        self.commit('delete')
        self.git('config', 'status.showUntrackedFiles', 'no')
        self.write(self.root, '.git/info/exclude', '.sstack/wiki/lost.md\n')
        self.page('lost', 'draft', summary='draft')
        self.assertEqual(self.cli('revert', 'lost')[0], 1)
        self.assertIn('draft', (self.d / 'lost.md').read_text(encoding='utf-8'))

    def test_broken_git_never_commits_parent(self):
        self.git('init', '-q', cwd=self.home)
        d = self.home / '.sstack/wiki'
        self.page('g', 'text', d=d)
        (d / '.git').mkdir()
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(W.commit_global('test'))
        self.assertEqual(self.git('status', '--porcelain', cwd=self.home).splitlines()[0][:2], '??')

    def test_partial_identity_fallback(self):
        from unittest import mock
        d = self.home / '.sstack/wiki'
        self.page('g', 'text', d=d)
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0='user.email', GIT_CONFIG_VALUE_0='test@example.com')
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stderr(io.StringIO()):
            self.assertTrue(W.commit_global('test'))
        self.assertEqual(self.git('log', '-1', '--format=%an <%ae>', cwd=d), 'sstack <sstack@localhost>')

    def test_global_clis_without_git(self):
        d = self.home / '.sstack/wiki'
        self.page('g', 'text', d=d)
        env = dict(os.environ, PATH=str(self.home / 'empty-path'))
        for cmd in (('sstack-wiki', 'index', '--scope', 'global'), ('sstack-lessons', 'add', '--scope', 'global', 'A lesson')):
            result = subprocess.run([sys.executable, str(REPO / 'bin' / cmd[0]), *cmd[1:]], cwd=self.root, env=env, capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('warning', result.stderr)


class ReviewRegressions2(WikiCLIFixture, WikiBase):
    def test_set_updated_leaves_one_row_that_frontmatter_reads(self):
        out = W.set_updated('---\nmeta:\n  updated: 1111\nupdated: 2222\n---\nx\n', 'beef')
        self.assertEqual(W.frontmatter(out)['updated'], 'beef')
        self.assertEqual(sum(W.is_updated(r) for r in out.splitlines()), 1)

    def test_drive_qualified_name_refused(self):
        self.commit()
        code, _, err = self.cli('history', 'D:evil')
        self.assertEqual(code, 1)
        self.assertIn('invalid page name', err)

    def test_global_history_ignores_parent_repo_behind_broken_git(self):
        self.git('init', '-q', cwd=self.home)
        d = self.home / '.sstack/wiki'
        self.page('g', 'text', d=d)
        (d / '.git').mkdir()
        self.assertIsNone(W.page_repo('global', d))
        self.assertFalse(W.own_repo(d))

    def test_bracketed_name_reverts_only_itself(self):
        self.commit()
        for n in ('guide[12]', 'guide1', 'guide2'):
            self.page(n, 'v1', summary=n)
        first = self.commit('v1')
        for n in ('guide[12]', 'guide1', 'guide2'):
            self.page(n, 'v2', summary=n)
        self.commit('v2')
        self.assertEqual(self.cli('revert', 'guide[12]', '--commit', first)[0], 0)
        self.assertIn('v1', (self.d / 'guide[12].md').read_text(encoding='utf-8'))
        for n in ('guide1', 'guide2'):
            self.assertIn('v2', (self.d / f'{n}.md').read_text(encoding='utf-8'))

    def test_symlinked_index_refused_before_any_write(self):
        self.commit()
        self.page('a', 'v1', summary='a')
        first = self.commit('v1')
        self.page('a', 'v2', summary='a')
        self.commit('v2')
        outside = self.root / 'outside.txt'
        outside.write_text('keep\n', encoding='utf-8')
        (self.d / 'index.md').unlink(missing_ok=True)
        (self.d / 'index.md').symlink_to(outside)
        code, _, err = self.cli('revert', 'a', '--commit', first)
        self.assertEqual(code, 1)
        self.assertIn('symlink', err)
        self.assertEqual(outside.read_text(encoding='utf-8'), 'keep\n')
        self.assertIn('v2', (self.d / 'a.md').read_text(encoding='utf-8'))

    def test_assume_unchanged_edit_is_not_overwritten(self):
        self.commit()
        self.page('draft', 'v1', summary='d')
        first = self.commit('v1')
        self.page('draft', 'v2', summary='d')
        self.commit('v2')
        self.git('update-index', '--assume-unchanged', '.sstack/wiki/draft.md')
        self.page('draft', 'WIP', summary='d')
        self.assertEqual(self.cli('revert', 'draft', '--commit', first)[0], 1)
        self.assertIn('WIP', (self.d / 'draft.md').read_text(encoding='utf-8'))

    def test_separate_git_dir_is_not_own_repo(self):
        d = self.home / '.sstack/wiki'
        self.page('g', 'text', d=d)
        self.git('init', '-q', '--separate-git-dir', str(self.home / 'meta'), cwd=d)
        self.assertFalse(W.own_repo(d))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(W.commit_global('t'))
