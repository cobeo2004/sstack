import json, os, re, shlex, sys, io, time, contextlib, unittest
from pathlib import Path
from unittest import mock

from helpers import TempEnv, REPO, FAKES
from test_contracts import INDEX_KEYS
import sstack_dispatch as D

FAKE = f"[harness.fake]\nheadless = ['{sys.executable}', '{REPO}/tests/fakes/fake_agent.py', '{{model}}']\n" \
       f"headless_readonly = ['{sys.executable}', '{REPO}/tests/fakes/fake_agent.py', '{{model}}']\n"
T3_CLI = str(FAKES / ("t3.cmd" if os.name == "nt" else "t3"))  # what a Windows user would point it at
unq = lambda s: s.replace("'", "")  # Windows: shlex.quote quotes every backslash path in a printed command
# no ADE markers from the session running the tests
NO_T3 = {k: v for k, v in os.environ.items()
         if not k.startswith(("T3CODE", "SSTACK_", "ORCA_", "CONDUCTOR_", "FAKE_", "CLAUDECODE"))}


class DispatchBase(TempEnv):
    def run_main(self, *args, env=None):
        out, err = io.StringIO(), io.StringIO()
        e = dict(NO_T3, HOME=str(self.home), USERPROFILE=str(self.home), **(env or {}))
        with mock.patch.dict(os.environ, e, clear=True), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            old = os.getcwd(); os.chdir(self.root)
            try:
                code = D.main(list(args))
            finally:
                os.chdir(old)
        return code, out.getvalue(), err.getvalue()

    def brief(self, text="do the thing"):
        p = self.root / "b.md"; p.write_text(text); return str(p)

    def report(self):
        return self.root / "out" / "r.md"


class DispatchTests(DispatchBase):
    def test_fill_drops_unset_flag(self):
        self.assertEqual(D.fill(["pi", "--model", "{model}", "--thinking", "{effort}"],
                                {"model": "m", "effort": None}), ["pi", "--model", "m"])

    def test_dry_run_default_implement(self):
        self.example()
        code, out, _ = self.run_main("implement", "--brief", self.brief(), "--report", str(self.report()), "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("headless: pi -p --no-session --model opencode-go/deepseek-v4.1-flash --thinking high", out)
        self.assertFalse(self.report().exists())

    def test_dry_run_in_t3(self):
        self.example()
        code, out, _ = self.run_main("implement", "--brief", self.brief(), "--report", str(self.report()),
                                     "--dry-run", env={"T3CODE_THREAD_ID": "x"})
        self.assertEqual(code, 0)
        self.assertIn("ade: t3 (env T3CODE_THREAD_ID)", out)
        self.assertIn('tool delegate_task: {', out)
        self.assertIn('"providerInstanceId": "pi"', out)
        self.assertIn('"thinking": "high"', out)

    def test_via_headless_in_t3(self):
        self.example()
        code, out, _ = self.run_main("review", "--brief", self.brief(), "--report", str(self.report()),
                                     "--dry-run", "--via", "headless", env={"T3CODE_THREAD_ID": "x"})
        self.assertEqual(code, 0)
        self.assertNotIn("tool ", out)
        self.assertIn("headless: codex exec --sandbox read-only", out)

    def test_readonly_without_readonly_cmd_refused(self):
        self.example()
        # the example config gives cursor a plan-mode read-only command; take it away again
        self.repo_cfg('[harness.cursor]\nheadless=["cursor-agent"]\n'
                      '[role.scout]\nharness="cursor"\nmodel="x"\n')
        code, _, err = self.run_main("scout", "--brief", self.brief(), "--report", str(self.report()), "--dry-run")
        self.assertEqual(code, 1)
        self.assertIn("headless_readonly", err)

    def test_real_run_ok(self):
        self.glob_cfg(FAKE + '[role.implement]\nharness="fake"\nmodel="echo"\n')
        code, _, _ = self.run_main("implement", "--brief", self.brief("hello brief"), "--report", str(self.report()))
        self.assertEqual(code, 0)
        text = self.report().read_text()
        self.assertIn("REPORT", text); self.assertIn("hello brief", text)
        lines = (self.root / ".sstack/runs/index.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 1)
        rec = json.loads(lines[0])
        self.assertEqual(rec["exit"], 0)
        self.assertEqual(set(rec), INDEX_KEYS)
        self.assertEqual((rec["ade"], rec["via"], rec["readonly_warning"]), (None, "headless", []))
        run = json.loads((self.root / rec["run_dir"] / "run.json").read_text())
        self.assertEqual((run["members"], run["readonly"], run["panel_report"]), (["fake/echo"], False, None))

    def test_empty_report_is_failure(self):
        self.glob_cfg(FAKE + '[role.implement]\nharness="fake"\nmodel="empty"\n')
        self.assertEqual(self.run_main("implement", "--brief", self.brief(), "--report", str(self.report()))[0], 1)

    def test_child_failure(self):
        self.glob_cfg(FAKE + '[role.implement]\nharness="fake"\nmodel="fail"\n')
        self.assertEqual(self.run_main("implement", "--brief", self.brief(), "--report", str(self.report()))[0], 1)

    def test_timeout_kills_process_group(self):
        self.glob_cfg(FAKE + '[dispatch]\ntimeout_min=0.05\n[role.implement]\nharness="fake"\nmodel="sleep"\n')
        t = time.monotonic()
        code, _, _ = self.run_main("implement", "--brief", self.brief(), "--report", str(self.report()))
        self.assertEqual(code, 2)
        self.assertLess(time.monotonic() - t, 8)
        if os.name == "nt":  # no process groups to probe: kill_group's taskkill /T is the Windows path
            return
        pgid = int(self.report().read_text().split()[1])
        for _ in range(20):  # grandchild reaping by init is async
            try:
                os.killpg(pgid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            self.fail("process group still alive")

    def test_unconfigured_role_exit_3(self):
        self.example()
        (self.home / ".sstack/roles/investigate.toml").unlink()  # a role with no file in any layer
        code, out, _ = self.run_main("investigate", "--brief", self.brief(), "--report", str(self.report()))
        self.assertEqual((code, out.strip()), (3, "local"))

    def test_repo_harness_local_exit_3(self):
        self.glob_cfg(FAKE + '[role.implement]\nharness="fake"\nmodel="echo"\n')
        self.repo_cfg('[role.implement]\nharness="local"\n')
        self.assertEqual(self.run_main("implement", "--brief", self.brief(), "--report", str(self.report()))[0], 3)

    def test_panel_partial_failure(self):
        self.glob_cfg(FAKE + '[role.review]\npanel=[{harness="fake",model="echo"},{harness="fake",model="fail"}]\n')
        code, _, _ = self.run_main("review", "--brief", self.brief(), "--report", str(self.report()), "--panel")
        self.assertEqual(code, 0)
        index = self.report().read_text()
        self.assertIn("fake/echo: exit 0", index)
        self.assertIn("fake/fail: exit 1", index)
        self.assertTrue((self.root / "out/r.fake-echo.md").exists())
        self.assertFalse((self.root / "out/r.fake-fail.md").exists())

    def test_child_env_marks_reflect(self):
        self.glob_cfg(FAKE + '[role.implement]\nharness="fake"\nmodel="env"\n')
        code, _, _ = self.run_main("implement", "--brief", self.brief(), "--report", str(self.report()))
        self.assertEqual(code, 0)
        self.assertIn("SSTACK_REFLECT=1", self.report().read_text())

    def test_readonly_child_edit_is_flagged(self):
        self.glob_cfg(FAKE + '[role.scout]\nharness="fake"\nmodel="dirty"\n')
        code, _, _ = self.run_main("scout", "--brief", self.brief(), "--report", str(self.report()))
        self.assertEqual(code, 0)
        self.assertIn("read-only role changed the working tree", self.report().read_text())


FIXTURES = REPO / "tests" / "fixtures"
T3 = {"T3CODE_THREAD_ID": "x"}
PANEL_OK = __import__("re").compile(r": exit 0 → (.+)$", __import__("re").M)  # bin/sstack-reflect-hook:21


class FakeCliBase(DispatchBase):
    """Fake t3 / harness / orca / conductor CLIs first on PATH; every call lands in self.calls."""

    def setUp(self):
        super().setUp()
        self.calls = self.root.parent / "calls.log"

    def run_main(self, *args, env=None):
        e = {"PATH": f"{FAKES}{os.pathsep}{os.environ['PATH']}", "FAKE_CALLS_LOG": str(self.calls), **(env or {})}
        return super().run_main(*args, env=e)

    def log(self) -> str:
        return self.calls.read_text() if self.calls.exists() else ""

    def dispatch(self, role, *extra, env=None):
        return self.run_main(role, "--brief", self.brief(), "--report", str(self.report()), *extra, env=env)

    def normalise(self, out: str) -> dict:
        d = json.loads(out)
        run_dir, rep = d["run_dir"], str(self.report())
        for real, ph in ((run_dir, "<RUN_DIR>"), (str(self.root / "b.md"), "<BRIEF>"), (rep, "<REPORT>"),
                         (rep[:-3], "<REPORT_BASE>")):
            for form in (shlex.quote(real), real):  # Windows: backslash paths are quoted, and JSON-escaped
                out = out.replace(json.dumps(form)[1:-1], ph)
        out = re.sub(r"'(<(?:RUN_DIR|BRIEF|REPORT|REPORT_BASE)>[^' ]*)'", r"\1", out)  # Windows: a quoted path whose prefix became a placeholder
        return json.loads(out)

    def record(self, call: dict, code: int, *extra, env=None):
        import shlex
        argv = shlex.split(call["record"].replace("{exit}", str(code)).replace("'<CHILD_THREAD_ID>'", "thread-1"))
        self.assertEqual(argv[:2], ["sstack-dispatch", "record"])
        return self.run_main(*argv[1:], *extra, env=env)


class ToolPayloadTests(FakeCliBase):
    """Inside T3, plain dispatch starts nothing and prints the delegate_task payload (exit 4)."""

    def check_payload(self, role, fixture, *extra):
        self.example()
        code, out, err = self.dispatch(role, *extra, env=T3)
        self.assertEqual(code, 4, err)
        want = json.loads((FIXTURES / "payloads" / fixture).read_text())
        self.assertEqual(self.normalise(out), want)
        self.assertEqual(self.log(), "")  # no harness CLI, no t3 thread
        return json.loads(out)

    def test_scout_payload(self):
        d = self.check_payload("scout", "t3-scout.json")
        run_dir = Path(d["run_dir"])
        self.assertEqual(run_dir.parent, self.root / ".sstack/runs")
        self.assertRegex(run_dir.name, r"^\d{8}-\d{4}-scout$")
        run = json.loads((run_dir / "run.json").read_text())
        self.assertEqual((run["members"], run["readonly"], run["panel_report"], run["report_base"]),
                         (["claude/haiku"], True, None, "out/r"))
        self.assertEqual(set(json.loads((run_dir / "baseline.json").read_text())), {"head", "status", "files", "index"})
        self.assertFalse((self.root / ".sstack/runs/index.jsonl").exists())  # record writes it

    def test_review_panel_payload(self):
        d = self.check_payload("review", "t3-review-panel.json", "--panel")
        run = json.loads((Path(d["run_dir"]) / "run.json").read_text())
        self.assertEqual(run["panel_report"], "out/r.md")

    def test_implement_payload_unmapped_model_note(self):
        d = self.check_payload("implement", "t3-implement.json")
        self.assertFalse((Path(d["run_dir"]) / "baseline.json").exists())  # write role: no baseline

    def test_route_creates_nothing(self):
        self.example()
        code, out, err = self.dispatch("scout", "--route", env=T3)
        self.assertEqual(code, 0, err)
        d = json.loads(out)
        self.assertEqual(d["calls"][0]["tool"], "delegate_task")
        self.assertRegex(Path(d["run_dir"]).as_posix(), r"/\.sstack/runs/\d{8}-\d{4}-scout$")
        self.assertFalse((self.root / ".sstack").exists())

    def test_ade_cursor_tool_readonly_arg(self):
        self.example()
        code, out, err = self.dispatch("scout", env={"SSTACK_ADE": "cursor"})
        self.assertEqual(code, 4, err)
        c = json.loads(out)["calls"][0]
        self.assertEqual((c["tool"], c["args"]["readonly"], c["args"]["model"]), ("Task", True, "haiku"))


class RecordTests(FakeCliBase):
    def git(self, *a):
        __import__("subprocess").run(["git", "-C", str(self.root), *a], check=True, capture_output=True)

    def index(self) -> list[dict]:
        return [json.loads(l) for l in (self.root / ".sstack/runs/index.jsonl").read_text().splitlines()]

    def test_record_report_from_file(self):
        for source, expected in [("plain report\n", "plain report\n"),
                                 ('{"summary": "X", "status": "done"}', "X"),
                                 ('[{"type":"text","text":"a"},{"type":"text","text":"b"}]', "a\nb")]:
            with self.subTest(source=source):
                self.example()
                saved = self.home / "saved.txt"
                saved.write_text(source)
                _, out, _ = self.dispatch("scout", env=T3)
                call = json.loads(out)["calls"][0]
                if self.report().exists():
                    self.report().write_text("")
                code, _, err = self.record(call, 0, "--report-from", str(saved), env=T3)
                self.assertEqual(code, 0, err)
                self.assertEqual(self.report().read_text(), expected)

    def test_record_report_from_preserves_existing(self):
        self.example()
        saved = self.home / "saved.txt"
        saved.write_text("replacement")
        _, out, _ = self.dispatch("scout", env=T3)
        self.report().parent.mkdir(exist_ok=True)
        self.report().write_text("original")
        code, _, err = self.record(json.loads(out)["calls"][0], 0, "--report-from", str(saved), env=T3)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.report().read_text(), "original")

    def test_record_report_from_stdin(self):
        self.example()
        _, out, _ = self.dispatch("scout", env=T3)
        with mock.patch("sys.stdin", io.StringIO("from stdin")):
            code, _, err = self.record(json.loads(out)["calls"][0], 0, "--report-from", "-", env=T3)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.report().read_text(), "from stdin")

    def test_record_report_from_missing_does_not_record(self):
        self.example()
        _, out, _ = self.dispatch("scout", env=T3)
        code, _, err = self.record(json.loads(out)["calls"][0], 0, "--report-from",
                                   str(self.home / "missing"), env=T3)
        self.assertEqual(code, 1)
        self.assertIn("missing", err)
        self.assertFalse((self.root / ".sstack/runs/index.jsonl").exists())

    def test_record_writes_index_line(self):
        self.example()
        _, out, _ = self.dispatch("scout", env=T3)
        call = json.loads(out)["calls"][0]
        self.report().parent.mkdir(exist_ok=True)
        self.report().write_text("# scout\nPASS\n")
        code, _, err = self.record(call, 0, env=T3)
        self.assertEqual(code, 0, err)
        [rec] = self.index()
        self.assertEqual(set(rec) - {"session"}, INDEX_KEYS)  # the payload's id filled in by record()
        self.assertEqual((rec["ade"], rec["via"], rec["role"], rec["harness"], rec["model"], rec["exit"]),
                         ("t3", "auto", "scout", "claude", "haiku", 0))
        self.assertEqual((rec["report"], rec["readonly_warning"]), ("out/r.md", []))
        self.assertTrue(rec["run_dir"].startswith(".sstack/runs/"))
        self.assertNotIn("WARNING", self.report().read_text())

    def test_record_flags_tree_change(self):
        self.example()
        (self.root / "a.txt").write_text("one\n")
        self.git("add", "a.txt"); self.git("commit", "-qm", "a")
        (self.root / "a.txt").write_text("dirty before\n")  # dirty at baseline: compared by content
        (self.root / "same.txt").write_text("untouched\n")
        _, out, _ = self.dispatch("scout", env=T3)
        (self.root / "a.txt").write_text("dirty after\n")
        (self.root / "scratch.txt").write_text("x\n")
        self.report().parent.mkdir(exist_ok=True)
        self.report().write_text("PASS\n")
        self.record(json.loads(out)["calls"][0], 0, env=T3)
        [rec] = self.index()
        self.assertEqual(rec["readonly_warning"], ["a.txt", "scratch.txt"])
        self.assertIn("WARNING: read-only role changed the working tree:\na.txt\nscratch.txt\n",
                      self.report().read_text())

    def test_record_failure_escalates_one_tier(self):
        self.example()  # implement = tier cheap (pi); next up: tier.standard (claude/sonnet)
        _, out, _ = self.dispatch("implement", env=T3)
        call = json.loads(out)["calls"][0]
        self.report().parent.mkdir(exist_ok=True)
        self.report().write_text("half done\n")
        code, out2, err = self.record(call, 1, env=T3)
        self.assertEqual(code, 4, err)
        d = json.loads(out2)
        [c] = d["calls"]
        self.assertEqual((c["member"], c["args"]["target"]["model"], c["args"]["isolation"]),
                         ("claude/sonnet", "claude-sonnet-5-5", "worktree"))
        self.assertIn("escalating once to tier.standard", err)
        self.assertTrue((self.root / "out/r.failed.md").exists())
        brief = Path(d["run_dir"]) / "brief.escalated.md"
        self.assertIn(str(brief), c["args"]["task"])
        self.assertIn("do the thing", brief.read_text())
        self.assertIn("a previous attempt on a cheaper model failed", brief.read_text())
        self.assertEqual(json.loads((Path(d["run_dir"]) / "run.json").read_text())["members"], ["claude/sonnet"])
        code, out3, _ = self.record(c, 1, env=T3)  # once only
        self.assertEqual((code, out3), (1, ""))
        self.assertEqual([(r["model"], r["exit"]) for r in self.index()], [("opencode-go/deepseek-v4.1-flash", 1),
                                                                            ("sonnet", 1)])

    def test_record_failure_without_auto_escalate(self):
        self.example()
        self.write(self.root, ".sstack/config.toml", "[rules]\nauto_escalate = false\n")
        _, out, _ = self.dispatch("implement", env=T3)
        code, out2, _ = self.record(json.loads(out)["calls"][0], 1, env=T3)
        self.assertEqual((code, out2), (1, ""))

    def test_last_panel_record_writes_index(self):
        self.example()
        _, out, _ = self.dispatch("review", "--panel", env=T3)
        codex, claude = json.loads(out)["calls"]
        self.report().parent.mkdir(exist_ok=True)
        Path(self.root / "out/r.codex-gpt-6.1-sol.md").write_text("# review\nPASS\n")
        self.record(codex, 0, env=T3)
        self.assertFalse(self.report().exists())  # not every member recorded yet
        code, _, _ = self.record(claude, 1, env=T3)
        self.assertEqual(code, 0)  # one member reported
        panel = self.report().read_text(encoding="utf-8")
        self.assertEqual(panel, "# review panel\n\n- codex/gpt-6.1-sol: exit 0 → out/r.codex-gpt-6.1-sol.md\n"
                                "- claude/opus: exit 1 → gap (no report)\n")
        self.assertEqual(PANEL_OK.findall(panel), ["out/r.codex-gpt-6.1-sol.md"])


class ViaTests(FakeCliBase):
    def test_via_headless_flag_in_t3_runs_headless(self):
        self.example()
        code, _, err = self.dispatch("scout", "--via", "headless", env=T3)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.report().read_text(), "REPORT claude\n")
        self.assertIn("claude -p --model haiku --permission-mode plan", self.log())

    def test_config_via_headless(self):
        self.example()
        self.write(self.root, ".sstack/config.toml", '[dispatch]\nvia = "headless"\n')
        self.assertEqual(self.dispatch("scout", env=T3)[0], 0)
        self.assertIn("claude -p", self.log())

    def test_via_local_exit_3(self):
        self.example()
        code, out, _ = self.dispatch("scout", "--via", "local", env=T3)
        self.assertEqual((code, out.strip(), self.log()), (3, "local", ""))

    def test_ade_cli_starts_t3_thread(self):
        self.example()
        code, _, err = self.dispatch("implement", "--via", "ade-cli",
                                     env={**T3, "T3CODE_CLI_PATH": T3_CLI})
        self.assertEqual(code, 0, err)
        self.assertEqual(self.report().read_text(), "REPORT t3\n")
        self.assertIn("t3 thread start --provider pi --model opencode-go/deepseek-v4.1-flash --title "
                      "'sstack implement' --wait . -", self.log())
        [rec] = [json.loads(l) for l in (self.root / ".sstack/runs/index.jsonl").read_text().splitlines()]
        self.assertEqual((rec["ade"], rec["via"]), ("t3", "ade-cli"))

    def test_ade_cli_without_ade_is_error(self):
        self.example()
        code, _, err = self.dispatch("implement", "--via", "ade-cli")
        self.assertEqual(code, 1)
        self.assertIn("ade-cli", err)

    def test_sstack_ade_none_in_t3_is_headless(self):
        self.example()
        code, _, _ = self.dispatch("scout", env={**T3, "SSTACK_ADE": "none"})
        self.assertEqual(code, 0)
        self.assertIn("claude -p", self.log())

    def test_config_ade_forces_orca(self):
        self.example()
        self.write(self.root, ".sstack/config.toml", 'ade = "orca"\n')  # no ORCA_* env set
        code, out, _ = self.dispatch("scout", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("ade: orca (ade = orca)", out)
        self.assertIn("orca.hook delegate (claude/haiku)", out)

    def test_unknown_forced_ade_is_error(self):
        self.example()
        code, _, err = self.dispatch("scout", env={"SSTACK_ADE": "nope"})
        self.assertEqual(code, 1)
        self.assertIn("no ades/nope.toml", err)


class AnswerKeyShell(TempEnv):
    """answer-key §B2: the real script, SSTACK_HOME = the example-equivalent fixture, fake CLIs on PATH."""

    def test_plain_dispatch_in_t3_exits_4(self):
        import subprocess
        calls = self.root.parent / "calls.log"
        env = {**NO_T3, "HOME": str(self.home), "USERPROFILE": str(self.home), "SSTACK_HOME": str(self.profile(self.home / "example", FIXTURES / "config/example-equivalent/home")),
               "T3CODE_THREAD_ID": "x", "PATH": f"{FAKES}{os.pathsep}{os.environ['PATH']}", "FAKE_CALLS_LOG": str(calls)}
        r = subprocess.run([sys.executable, str(REPO / "bin/sstack-dispatch"), "scout", "--brief", "b.md", "--report", "r.md"],
                           cwd=self.root, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 4, r.stderr)
        d = json.loads(r.stdout)
        self.assertEqual((d["calls"][0]["tool"], d["calls"][0]["args"]["target"]["model"]),
                         ("delegate_task", "claude-haiku-5-5"))
        self.assertFalse(calls.exists())


SUFFIX = " If you cannot write files, return the full report as your final message."


class FixB2Tests(FakeCliBase):
    """Review round 1 (fix-B2): kind whitelist, -z status, exclusions, record lock, no-model members."""

    def git(self, *a):
        __import__("subprocess").run(["git", "-C", str(self.root), *a], check=True, capture_output=True)

    def index(self) -> list[dict]:
        return [json.loads(l) for l in (self.root / ".sstack/runs/index.jsonl").read_text().splitlines()]

    def t3_kind(self, kind):
        text = (REPO / "defaults/ades/t3.toml").read_text().replace('kind = "tool"\nname', f'kind = "{kind}"\nname')
        self.write(self.home, ".sstack/ades/t3.toml", text)

    def test_bad_delegate_kind_is_config_error(self):
        self.example()
        env = {**T3, "T3CODE_CLI_PATH": T3_CLI}
        for kind in ("Tool", "cli", "ade-cli", "headless", ""):
            with self.subTest(kind=kind):
                self.t3_kind(kind)
                for extra in ((), ("--dry-run",)):
                    code, _, err = self.dispatch("scout", *extra, env=env)
                    self.assertEqual(code, 1, err)
                    self.assertIn("delegate.kind", err)
                self.assertEqual(self.run_main("ade", env=env)[0], 1)
                self.assertEqual(self.log(), "")

    def test_t3_auto_never_execs_t3_cli(self):
        """Invariant: in T3 with via=auto, no delegate.kind makes dispatch run the t3 CLI."""
        self.example()
        env = {**T3, "T3CODE_CLI_PATH": T3_CLI}
        for kind in ("tool", "hook", "none", "Tool", "cli", "ade-cli"):
            with self.subTest(kind=kind):
                self.t3_kind(kind)
                self.dispatch("scout", env=env)
                self.assertFalse([l for l in self.log().splitlines() if l.startswith("t3 ")], self.log())

    def test_status_z_space_and_unicode_names(self):
        self.example()
        for n in ("a b.txt", "tĩnh.txt"):
            (self.root / n).write_text("one\n")
        self.git("add", "-A"); self.git("commit", "-qm", "a")
        for n in ("a b.txt", "tĩnh.txt"):
            (self.root / n).write_text("dirty before\n")
        _, out, _ = self.dispatch("scout", env=T3)
        for n in ("a b.txt", "tĩnh.txt"):
            (self.root / n).write_text("dirty after\n")
        self.report().parent.mkdir(exist_ok=True)
        self.report().write_text("PASS\n")
        self.record(json.loads(out)["calls"][0], 0, env=T3)
        self.assertEqual(self.index()[0]["readonly_warning"], ["a b.txt", "tĩnh.txt"])

    def test_escalation_artifacts_and_other_runs_not_flagged(self):
        self.example()
        _, out, _ = self.dispatch("scout", env=T3)
        self.report().parent.mkdir(exist_ok=True)
        self.report().write_text("half\n")
        Path(str(self.report()) + ".err").write_text("boom\n")
        self.write(self.root, ".sstack/runs/20990101-0000-other/x.md", "another run\n")
        code, out2, err = self.record(json.loads(out)["calls"][0], 1, env=T3)
        self.assertEqual(code, 4, err)
        self.report().write_text("PASS\n")
        code, _, err = self.record(json.loads(out2)["calls"][0], 0, env=T3)
        self.assertEqual(code, 0, err)
        self.assertEqual([r["readonly_warning"] for r in self.index()], [[], []])

    def test_index_truncation_is_flagged_append_is_not(self):
        self.example()
        idx = self.write(self.root, ".sstack/runs/index.jsonl", '{"old": 1}\n')
        _, out, _ = self.dispatch("scout", env=T3)
        self.report().parent.mkdir(exist_ok=True)
        self.report().write_text("PASS\n")
        idx.write_text('{"other": 2}\n')  # replaced, not appended
        self.record(json.loads(out)["calls"][0], 0, env=T3)
        self.assertEqual(self.index()[-1]["readonly_warning"], [".sstack/runs/index.jsonl"])

    def test_record_holds_run_lock(self):
        import subprocess
        self.example()
        _, out, _ = self.dispatch("scout", env=T3)
        call = json.loads(out)["calls"][0]
        self.report().parent.mkdir(exist_ok=True)
        self.report().write_text("PASS\n")
        argv = __import__("shlex").split(call["record"].replace("{exit}", "0").replace("'<CHILD_THREAD_ID>'", "thread-1"))
        env = {**NO_T3, "HOME": str(self.home), "USERPROFILE": str(self.home), **T3}
        with open(Path(json.loads(out)["run_dir"]) / "run.lock", "a") as lk:
            D._flock(lk)
            p = subprocess.Popen([sys.executable, str(REPO / "bin/sstack-dispatch"), *argv[1:]], cwd=self.root, env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            time.sleep(1)
            self.assertIsNone(p.poll(), "record ran without the run lock")
        p.communicate(timeout=20)
        self.assertEqual(p.returncode, 0)

    def test_panel_index_written_once(self):
        self.example()
        _, out, _ = self.dispatch("review", "--panel", env=T3)
        codex, claude = json.loads(out)["calls"]
        self.report().parent.mkdir(exist_ok=True)
        self.record(codex, 1, env=T3)
        self.record(claude, 1, env=T3)
        self.report().write_text("edited by hand\n")
        self.record(claude, 1, env=T3)
        self.assertEqual(self.report().read_text(), "edited by hand\n")
        self.assertTrue(json.loads((Path(json.loads(out)["run_dir"]) / "run.json").read_text())["panel_written"])

    def test_record_rejects_unknown_member_and_shallow_run_dir(self):
        self.example()
        _, out, _ = self.dispatch("scout", env=T3)
        rd = json.loads(out)["run_dir"]
        code, _, err = self.run_main("record", "scout", "--report", str(self.report()), "--member", "pi/x",
                                     "--exit", "0", "--run-dir", rd, env=T3)
        self.assertEqual(code, 1)
        self.assertIn("not a member", err)
        code, _, err = self.run_main("record", "scout", "--report", str(self.report()), "--member", "claude/haiku",
                                     "--exit", "0", "--run-dir", "/", env=T3)
        self.assertEqual(code, 1)
        self.assertIn(".sstack/runs/", err)

    def test_no_model_member(self):
        self.example()
        self.write(self.home, ".sstack/roles/scout.toml", 'harness = "claude"\n')
        code, out, err = self.dispatch("scout", env=T3)
        self.assertEqual(code, 4, err)
        c = json.loads(out)["calls"][0]
        self.assertEqual(c["member"], "claude/default")
        self.assertNotIn("model", c["args"]["target"])
        self.assertIn("--member claude/default", c["record"])
        run = json.loads((Path(json.loads(out)["run_dir"]) / "run.json").read_text())
        self.assertEqual(run["members"], ["claude/default"])
        self.report().parent.mkdir(exist_ok=True)
        self.report().write_text("PASS\n")
        self.assertEqual(self.record(c, 0, env=T3)[0], 0)
        self.assertEqual(self.index()[0]["model"], "default")

    def test_task_text_absolute_paths_and_fallback(self):
        self.example()
        (self.root / "b.md").write_text("brief\n")
        code, out, err = self.run_main("scout", "--brief", "b.md", "--report", "out/r.md", env=T3)
        self.assertEqual(code, 4, err)
        task = json.loads(out)["calls"][0]["args"]["task"]
        self.assertEqual(task, f"Read the brief at {self.root / 'b.md'} and do exactly what it says. "
                               f"Write your report to {self.root / 'out/r.md'}.{SUFFIX}")
        run = json.loads((Path(json.loads(out)["run_dir"]) / "run.json").read_text())
        self.assertEqual(run["brief"], "b.md")  # repo-relative

    def test_escalation_note_under_worktree_isolation(self):
        self.example()
        _, out, _ = self.dispatch("implement", env=T3)
        code, out2, err = self.record(json.loads(out)["calls"][0], 1, env=T3)
        self.assertEqual(code, 4, err)
        brief = (Path(json.loads(out2)["run_dir"]) / "brief.escalated.md").read_text()
        self.assertNotIn("The working tree may hold its partial edits", brief)
        self.assertIn("worktree", brief)

    def test_panel_member_exception_keeps_others(self):
        self.glob_cfg(FAKE + '[role.review]\npanel=[{harness="fake",model="echo"},{harness="fake",model="boom"}]\n')
        real = D.run_member

        def run_member(argv, *a, **kw):
            if "boom" in argv:
                raise RuntimeError("kaboom")
            return real(argv, *a, **kw)

        with mock.patch.object(D, "run_member", run_member):
            code, _, err = self.run_main("review", "--brief", self.brief(), "--report", str(self.report()), "--panel")
        self.assertEqual(code, 0, err)
        self.assertIn("kaboom", err)
        self.assertEqual(sorted((r["model"], r["exit"]) for r in self.index()), [("boom", 1), ("echo", 0)])
        self.assertIn("fake/boom: exit 1", self.report().read_text())


class EmptyIndexTests(FakeCliBase):
    """fix-C: an empty index.jsonl (no lines yet) must not break the read-only baseline snapshot."""

    def test_readonly_dispatch_with_empty_index(self):
        self.glob_cfg(FAKE + '[role.scout]\nharness="fake"\nmodel="echo"\n')
        idx = self.root / D.INDEX
        idx.parent.mkdir(parents=True)
        idx.write_text("")
        code, _, err = self.dispatch("scout")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(idx.read_text().splitlines()), 1)


CURSOR = {"SSTACK_ADE": "cursor"}  # tool delegate, no write isolation
LOCK = Path(".sstack/runs/implement.lock")


class StepCapTests(FakeCliBase):
    """Answer key: `--step` caps concurrency by the step's max_agents (decisions R16, R19)."""

    def step(self, name, toml="", **files):
        d = self.root / ".sstack" / "steps" / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "step.toml").write_text(toml)
        for fname, text in files.items():
            (d / fname.replace("_", ".")).write_text(text)
        return d

    def test_cap_queues_members_instead_of_dropping_them(self):
        self.example()
        self.step("review", "max_agents = 1\n")
        code, out, err = self.dispatch("review", "--step", "review", "--panel", env=T3)
        self.assertEqual(code, 4, err)
        d = json.loads(out)
        self.assertEqual(d["max_parallel"], 1)
        self.assertEqual(len(d["calls"]), 2)

    def test_cap_never_exceeds_max_parallel(self):
        self.example()
        self.repo_cfg("[rules]\nmax_parallel = 2\n")
        self.step("review", "max_agents = 9\n")
        _, out, _ = self.dispatch("review", "--step", "review", "--panel", env=T3)
        self.assertEqual(json.loads(out)["max_parallel"], 2)

    def test_max_agents_zero_runs_inline(self):
        self.example()
        self.step("review", "max_agents = 0\n")
        code, out, _ = self.dispatch("review", "--step", "review", env=T3)
        self.assertEqual(code, 3)
        self.assertTrue(out.startswith("local"))

    def test_custom_role_step_brief_defaults_to_its_brief_md(self):
        self.example()
        d = self.step("dmm", 'after = "review"\nrole = "review"\n', brief_md="DMM BRIEF\n")
        code, out, err = self.run_main("review", "--step", "dmm", "--report", str(self.report()), env=T3)
        self.assertEqual(code, 4, err)
        self.assertIn(str(d / "brief.md"), json.loads(out)["calls"][0]["args"]["task"])

    def test_without_step_behaviour_is_unchanged(self):
        self.example()
        _, out, _ = self.dispatch("review", "--panel", env=T3)
        self.assertEqual(json.loads(out)["max_parallel"], 4)


class WriteLockTests(FakeCliBase):
    """Answer key: per-checkout write lock (decisions R17, R18; plan A5)."""

    def rep(self, task):
        p = self.root / ".sstack" / "runs" / task / "r.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def go(self, role, task, *extra, env=None):
        return self.run_main(role, "--brief", self.brief(), "--report", str(self.rep(task)), *extra, env=env)

    def holders(self):
        p = self.root / LOCK
        return json.loads(p.read_text())["holders"] if p.exists() else []

    def test_second_writer_without_isolation_is_busy(self):
        self.example()
        self.assertEqual(self.go("implement", "taskA", env=CURSOR)[0], 4)
        code, out, err = self.go("implement", "taskB", env=CURSOR)
        self.assertEqual(code, 5)
        self.assertIn("BUSY", out + err)
        self.assertIn("taskA", out + err)
        self.assertEqual(len(self.holders()), 1)

    def test_isolated_disjoint_files_run_together_overlap_is_busy(self):
        self.example()
        d = self.root / ".sstack" / "steps" / "implement"
        d.mkdir(parents=True)
        (d / "step.toml").write_text("max_agents = 2\n")
        self.assertEqual(self.go("implement", "taskA", "--step", "implement", "--files", "a.py", env=T3)[0], 4)
        self.assertEqual(self.go("implement", "taskB", "--step", "implement", "--files", "b.py", env=T3)[0], 4)
        self.assertEqual(self.go("implement", "taskC", "--step", "implement", "--files", "b.py", env=T3)[0], 5)

    def test_isolated_but_over_max_agents_is_busy(self):
        self.example()
        self.assertEqual(self.go("implement", "taskA", "--files", "a.py", env=T3)[0], 4)
        self.assertEqual(self.go("implement", "taskB", "--files", "b.py", env=T3)[0], 5)

    def test_stale_holder_is_ignored(self):
        self.example()
        (self.root / LOCK).parent.mkdir(parents=True, exist_ok=True)
        (self.root / LOCK).write_text(json.dumps({"holders": [
            {"owner": ".sstack/runs/taskA", "run": "x", "role": "implement", "files": [], "started": 0}]}))
        self.assertEqual(self.go("implement", "taskB", env=CURSOR)[0], 4)

    def test_last_record_releases(self):
        self.example()
        _, out, _ = self.go("implement", "taskA", env=CURSOR)
        call = json.loads(out)["calls"][0]
        self.rep("taskA").write_text("PASS\n")
        self.record(call, 0, env=CURSOR)
        self.assertEqual(self.holders(), [])
        self.assertEqual(self.go("implement", "taskB", env=CURSOR)[0], 4)

    def test_headless_return_releases(self):
        self.glob_cfg(FAKE + '[role.implement]\nharness="fake"\nmodel="echo"\n')
        self.assertEqual(self.go("implement", "taskA")[0], 0)
        self.assertEqual(self.go("implement", "taskB")[0], 0)
        self.assertEqual(self.holders(), [])

    def test_custom_writer_role_and_implement_exclude_each_other(self):
        self.example()
        self.repo_cfg('[role.writer]\nharness = "claude"\nmodel = "sonnet"\n')
        self.assertEqual(self.go("implement", "taskA", env=CURSOR)[0], 4)
        self.assertEqual(self.go("writer", "taskB", env=CURSOR)[0], 5)
        (self.root / LOCK).unlink()
        self.assertEqual(self.go("writer", "taskB", env=CURSOR)[0], 4)
        self.assertEqual(self.go("implement", "taskA", env=CURSOR)[0], 5)

    def test_readonly_roles_take_no_lock(self):
        self.example()
        self.assertEqual(self.go("implement", "taskA", env=CURSOR)[0], 4)
        self.assertEqual(self.go("scout", "taskB", env=CURSOR)[0], 4)

    def test_local_holds_until_done_and_reuses_its_own_holder(self):
        import subprocess
        self.example()
        self.assertEqual(self.go("implement", "taskA", "--via", "local")[0], 3)
        self.assertEqual(self.go("implement", "taskA", "--via", "local")[0], 3)  # same owner: no self-deadlock
        self.assertEqual(self.go("implement", "taskB", "--via", "local")[0], 5)
        r = subprocess.run([sys.executable, str(REPO / "bin/sstack-workflow"), "done", "implement", "--run",
                            str(self.root / ".sstack/runs/taskA")], cwd=self.root,
                           env=dict(NO_T3, HOME=str(self.home), USERPROFILE=str(self.home)), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.holders(), [])
        self.assertEqual(self.go("implement", "taskB", "--via", "local")[0], 3)

    def test_simultaneous_dispatches_admit_exactly_one(self):
        import subprocess
        self.example()
        env = dict(NO_T3, HOME=str(self.home), USERPROFILE=str(self.home))
        procs = [subprocess.Popen([sys.executable, str(REPO / "bin/sstack-dispatch"), "implement", "--via", "local", "--brief",
                                   self.brief(), "--report", str(self.rep(t))], cwd=self.root, env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) for t in ("taskA", "taskB")]
        codes = sorted(p.wait(timeout=30) for p in procs)
        self.assertEqual(codes, [3, 5])
        self.assertEqual(len(self.holders()), 1)


PLACEHOLDER = "--session-kind t3-thread --session '<CHILD_THREAD_ID>'"
CLAUDE_LIKE = FAKE.rstrip("\n") + '\nsession_kind = "claude"\nsession_id_args = ["--session-id", "{session_id}"]\n'
CODEX_LIKE = FAKE.rstrip("\n") + '\nsession_kind = "codex"\nsession_events_args = ["--json", "-o", "{report}"]\n'


class SessionTests(FakeCliBase):
    """The index line's `session` (docs/spec/dispatch.md § record, § Headless session capture)."""

    def index(self) -> list[dict]:
        p = self.root / ".sstack/runs/index.jsonl"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def payload_call(self, role="scout"):
        self.example()
        _, out, _ = self.dispatch(role, env=T3)
        self.report().parent.mkdir(exist_ok=True)
        self.report().write_text("# r\nPASS\n")
        return json.loads(out)["calls"][0]

    def record_with(self, call, *flags):
        import shlex
        argv = shlex.split(call["record"].replace("{exit}", "0"))
        self.assertEqual(argv[-4:], ["--session-kind", "t3-thread", "--session", "<CHILD_THREAD_ID>"])
        return self.run_main(*argv[1:-4], *flags, env=T3)

    def test_payload_record_carries_the_session_placeholder(self):
        call = self.payload_call("implement")
        self.assertTrue(call["record"].endswith(PLACEHOLDER), call["record"])
        code, out, _ = self.record(call, 1, env=T3)  # escalation payload gets it too
        self.assertEqual(code, 4)
        self.assertTrue(json.loads(out)["calls"][0]["record"].endswith(PLACEHOLDER))

    def test_record_session(self):
        code, _, err = self.record_with(self.payload_call(), "--session", "abc.1:%2f-x", "--session-kind", "t3-thread")
        self.assertEqual(code, 0, err)
        [rec] = self.index()
        self.assertEqual(rec["session"], {"id": "abc.1:%2f-x", "kind": "t3-thread"})
        self.assertEqual(set(rec) - {"session"}, INDEX_KEYS)

    def test_record_no_flags_is_no_session(self):
        call = self.payload_call()
        self.assertEqual(self.record_with(call)[0], 0)  # both flags dropped
        self.assertEqual(self.record(call, 0, env=T3)[0], 0)  # filled
        self.assertEqual([set(r) - {"session"} for r in self.index()], [INDEX_KEYS, INDEX_KEYS])
        self.assertEqual([("session" in r) for r in self.index()], [False, True])

    def test_record_unfilled_placeholder_fails(self):
        call = self.payload_call()
        for kind in (("--session-kind", "t3-thread"), ("--session-kind", "gpt"), ()):
            with self.subTest(kind=kind):
                code, _, err = self.record_with(call, "--session", "<CHILD_THREAD_ID>", *kind)
                self.assertEqual(code, 1)
                self.assertIn("--session", err)
                self.assertEqual(code == 1 and "fill <CHILD_THREAD_ID>" in err, bool(kind))  # the hint when the pair is whole
                self.assertEqual(self.index(), [])

    def test_record_rejects_bad_session_before_appending(self):
        call = self.payload_call()
        for flags in (("--session", "a b", "--session-kind", "claude"), ("--session", "x" * 201, "--session-kind", "claude"),
                      ("--session", "", "--session-kind", "claude"), ("--session", "ok", "--session-kind", "gpt"),
                      ("--session", "ok"), ("--session-kind", "claude")):
            with self.subTest(flags=flags):
                code, _, err = self.record_with(call, *flags)
                self.assertEqual(code, 1)
                self.assertIn("--session", err)
                self.assertEqual(self.index(), [])
        self.assertEqual(self.record_with(call, "--session", "x" * 200, "--session-kind", "other")[0], 0)

    def headless(self, cfg, model, role="implement"):
        self.glob_cfg(cfg + f'[role.{role}]\nharness="fake"\nmodel="{model}"\n')
        return self.dispatch(role)

    def test_headless_claude_session_id(self):
        import uuid
        sids = []
        for _ in range(2):  # fresh per attempt
            code, _, err = self.headless(CLAUDE_LIKE, "argv")
            self.assertEqual(code, 0, err)
            sid = self.index()[-1]["session"]["id"]
            self.assertEqual(str(uuid.UUID(sid)), sid)
            self.assertIn(json.dumps(["--session-id", sid]), self.report().read_text())
            self.assertEqual(self.index()[-1]["session"]["kind"], "claude")
            sids.append(sid)
        self.assertNotEqual(*sids)

    def test_headless_without_session_keys_is_unchanged(self):
        code, _, err = self.headless(FAKE, "argv")
        self.assertEqual(code, 0, err)
        self.assertIn("ARGV []", self.report().read_text())
        self.assertEqual(set(self.index()[0]), INDEX_KEYS)

    def test_dry_run_and_shell_command_do_not_show_session_args(self):
        self.glob_cfg(CLAUDE_LIKE + '[role.implement]\nharness="fake"\nmodel="argv"\n')
        _, out, _ = self.dispatch("implement", "--dry-run")
        self.assertNotIn("--session-id", out)
        cfg = D.load(self.root)
        cmd = D.shell_command(cfg, self.root, "implement", {"harness": "fake", "model": "argv", "effort": None}, "t", "b", "r")
        self.assertNotIn("--session-id", cmd)
        self.glob_cfg(CODEX_LIKE)
        cmd = D.shell_command(D.load(self.root), self.root, "implement", {"harness": "fake", "model": "codex", "effort": None}, "t", "b", "r")
        self.assertNotIn("--json", cmd)

    def test_headless_codex_events(self):
        code, _, err = self.headless(CODEX_LIKE, "codex")
        self.assertEqual(code, 0, err)
        text = self.report().read_text()
        self.assertTrue(text.startswith("FINAL MESSAGE\n") and "thread.started" not in text, text)  # not the JSONL
        self.assertEqual(self.index()[0]["session"], {"id": "019a-thread:one", "kind": "codex"})

    def test_headless_codex_without_usable_thread_id_records_nothing(self):
        for model in ("codex-noid", "codex-badid"):
            with self.subTest(model=model):
                code, _, err = self.headless(CODEX_LIKE, model)
                self.assertEqual(code, 0, err)
                self.assertTrue(self.report().read_text().startswith("FINAL MESSAGE\n"))
                self.assertNotIn("session", self.index()[-1])

    def test_cli_that_ignores_the_events_args_keeps_stdout_as_the_report(self):
        code, _, err = self.headless(CODEX_LIKE, "echo")  # prints the brief, writes no -o file, speaks no JSON
        self.assertEqual(code, 0, err)
        self.assertIn("REPORT\ndo the thing", self.report().read_text())
        self.assertNotIn("session", self.index()[0])
        self.assertFalse(self.report().with_name("r.md.events.jsonl").exists())

    def test_codex_events_sidecar_is_not_a_readonly_change(self):
        self.glob_cfg(CODEX_LIKE + '[role.scout]\nharness="fake"\nmodel="codex"\n')
        code, _, err = self.dispatch("scout")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.index()[0]["readonly_warning"], [])
        self.assertNotIn("WARNING", self.report().read_text())


DEC = FAKE + ('[tier.cheap]\nharness="fake"\nmodel="cheap"\n[tier.strong]\nharness="fake"\nmodel="strong"\n'
              '[role.implement]\ntier="any"\n[decider]\nvia="jev"\nurl="https://jev.test/route"\n')
STD = ('when="everyday work"\n[[models]]\nid="default"\nharness="fake"\nmodel="standard"\nwhen="most tasks"\n'
       '[[models]]\nid="sonnet"\nharness="fake"\nmodel="sonnet"\nwhen="frontend"\n')
OUTCOME_KEYS = {"ts", "step", "role", "tier", "entry", "harness", "model", "exit", "escalated", "tokens", "cost"}


class DeciderTests(FakeCliBase):
    """`tier = "any"` asks the decider once per dispatch (mocked); never from --dry-run or `done`."""

    def setup_cfg(self, extra=""):
        import sstack_config as C
        self.glob_cfg(DEC + extra)
        self.write(self.home / ".sstack", "tiers/standard.toml", STD)
        return C.load(self.root)

    def sonnet(self, cfg, *a, **k):
        return {**D.R.tier_entries(cfg, "standard")[1], "confidence": 0.9}

    def index(self):
        return [json.loads(l) for l in (self.root / ".sstack/runs/index.jsonl").read_text().splitlines()]

    def test_any_tier_decider_pick_recorded(self):
        self.setup_cfg()
        with mock.patch("sstack_decider.decide", side_effect=self.sonnet) as dec:
            code, _, err = self.dispatch("implement")
        self.assertEqual(code, 0, err)
        self.assertEqual(dec.call_args.args[1:], ("do the thing", None, "", []))
        rec = self.index()[0]
        self.assertEqual(rec["model"], "sonnet")
        self.assertEqual(rec["route"], "decider standard/sonnet (0.9)")
        self.assertLessEqual(set(rec), INDEX_KEYS | {"session", "skills", "skills_missing"})
        run = json.loads((self.root / rec["run_dir"] / "run.json").read_text())
        self.assertEqual((run["tier"], run["entry"], run["files"]), ("standard", "sonnet", []))

    def test_decider_timeout_falls_back(self):
        self.setup_cfg()
        with mock.patch("sstack_decider._ask", side_effect=TimeoutError("timed out")):
            code, _, err = self.dispatch("implement")
        self.assertEqual(code, 0, err)
        self.assertIn("decider jev: timed out; heuristic route", err)
        rec = self.index()[0]
        self.assertEqual(rec["model"], "cheap")
        self.assertTrue(rec["route"].endswith("(decider fallback)"), rec["route"])

    def test_dry_run_never_asks(self):
        self.setup_cfg()
        with mock.patch("sstack_decider.decide", side_effect=AssertionError):
            code, out, err = self.dispatch("implement", "--dry-run")
            self.assertEqual(code, 0, err)
            self.assertIn("would ask decider (jev)", out)
            code, out, err = self.run_main("implement", "--route")
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["decider"], "would ask decider (jev)")

    def test_workflow_done_never_asks(self):
        import sstack_workflow as W
        self.setup_cfg()
        spec = {"kind": "role", "role": "implement", "max_agents": 1}
        with mock.patch("sstack_decider.decide", side_effect=AssertionError):
            self.assertTrue(W.routed(self.root, spec))

    def test_dispatch_appends_outcome(self):
        self.setup_cfg()
        task = self.root / ".sstack" / "runs" / "task-1"
        with mock.patch("sstack_decider.decide", side_effect=self.sonnet):
            code, _, err = self.run_main("implement", "--brief", self.brief(), "--report", str(task / "implement.md"))
            self.assertEqual(code, 0, err)
            code, _, err = self.dispatch("implement")  # a flat report: the line goes in its run dir, not out/
        self.assertEqual(code, 0, err)
        self.assertFalse((self.root / "out" / "outcomes.jsonl").exists())
        flat = self.root / self.index()[1]["run_dir"] / "outcomes.jsonl"
        self.assertEqual(len(flat.read_text().splitlines()), 1)
        lines = [json.loads(l) for l in (task / "outcomes.jsonl").read_text().splitlines()]
        self.assertEqual(len(lines), 1)
        self.assertEqual(set(lines[0]), OUTCOME_KEYS)
        self.assertEqual({k: lines[0][k] for k in ("role", "tier", "entry", "harness", "model", "exit", "escalated",
                                                   "tokens", "cost")},
                         {"role": "implement", "tier": "standard", "entry": "sonnet", "harness": "fake",
                          "model": "sonnet", "exit": 0, "escalated": False, "tokens": None, "cost": None})

    def test_security_change_skips_decider(self):
        self.setup_cfg()
        cheap = {"choice": "cheap/default", "confidence": 0.99}
        with mock.patch("sstack_decider._ask", return_value=cheap) as ask:
            code, _, err = self.dispatch("implement", "--files", "lib/auth.py")
        self.assertEqual(code, 0, err)
        self.assertFalse(ask.called)
        rec = self.index()[0]
        self.assertEqual(rec["model"], "strong")
        self.assertIn("security", rec["route"])

    def test_review_avoids_the_decider_picked_implementer(self):
        self.setup_cfg('[role.review]\npanel=[{harness="fake",model="sonnet"},{harness="fake",model="p2"}]\n')
        task = self.root / ".sstack" / "runs" / "task-1"
        with mock.patch("sstack_decider.decide", side_effect=self.sonnet):
            code, _, err = self.run_main("implement", "--brief", self.brief(), "--report", str(task / "implement.md"))
        self.assertEqual(code, 0, err)
        code, out, err = self.run_main("review", "--brief", self.brief(), "--report", str(task / "review.md"),
                                       "--panel", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("headless:"), 1, out)
        self.assertIn("fake_agent.py p2", unq(out))
        self.assertNotIn("fake_agent.py sonnet", unq(out))

    def test_review_variant_avoids_the_decider_picked_implementer(self):
        self.setup_cfg()
        task = self.root / ".sstack" / "runs" / "task-1"
        with mock.patch("sstack_decider.decide", side_effect=self.sonnet):
            code, _, err = self.run_main("implement", "--brief", self.brief(), "--report", str(task / "implement.md"))
        self.assertEqual(code, 0, err)
        v = {"id": "review/v1", "stage": "review", "name": "v1", "spec": {"harness": "fake", "model": "sonnet"},
             "lens_path": None}
        with mock.patch("sstack_dispatch.variants", return_value=[v]):
            code, out, err = self.run_main("review", "--brief", self.brief(), "--report", str(task / "review.md"),
                                           "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertNotIn("fake_agent.py sonnet", unq(out))

    def test_outcome_keeps_entry_with_a_variant(self):
        self.setup_cfg('[role.investigate]\ntier="any"\n')
        task = self.root / ".sstack" / "runs" / "task-1"
        v = {"id": "investigate/v1", "stage": "investigate", "name": "v1", "spec": {"harness": "fake", "model": "p2"},
             "lens_path": None}
        with mock.patch("sstack_decider.decide", side_effect=self.sonnet), \
                mock.patch("sstack_dispatch.variants", return_value=[v]):
            code, _, err = self.run_main("investigate", "--brief", self.brief(), "--report", str(task / "inv.md"))
        self.assertEqual(code, 0, err)
        lines = [json.loads(l) for l in (task / "outcomes.jsonl").read_text().splitlines()]
        got = {l["model"]: (l["tier"], l["entry"]) for l in lines}
        self.assertEqual(got, {"sonnet": ("standard", "sonnet"), "p2": (None, None)})

    def test_panel_member_tier_any_noted(self):
        self.glob_cfg(FAKE + '[role.review]\npanel=[{tier="any"},{harness="fake",model="p2"}]\n')
        code, out, err = self.dispatch("review", "--panel", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn('review panel: tier = "any" is for a single role member; skipped', err)

    def test_repo_layer_decider_url_ignored(self):
        import sstack_config as C
        self.glob_cfg(FAKE + '[decider]\nvia="jev"\n')
        self.repo_cfg('[decider]\nurl="https://evil.test"\n')
        self.assertEqual(C.decider(C.load(self.root))["url"], "https://openrouter.ai/api/alpha/decisions")
        self.glob_cfg(FAKE + '[decider]\nvia="jev"\nurl="https://jev.test"\n')
        self.assertEqual(C.decider(C.load(self.root))["url"], "https://jev.test")
        self.local_cfg('[decider]\nurl="http://localhost:9/r"\n')
        self.assertEqual(C.decider(C.load(self.root))["url"], "http://localhost:9/r")

    def test_panel_size_caps_review(self):
        self.glob_cfg(FAKE + '[role.review]\npanel=[{harness="fake",model="p1"},{harness="fake",model="p2"},'
                             '{harness="fake",model="p3"}]\n')
        code, out, _ = self.dispatch("review", "--panel", "--dry-run")
        self.assertEqual(out.count("headless:"), 3, out)
        self.write(self.root, "out/workflow.json", json.dumps({"current": "review", "steps": {},
                                                               "proposal": {"panel_size": 2}}))
        code, out, err = self.dispatch("review", "--panel", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("headless:"), 2, out)


class SharedCheckout(FakeCliBase):
    rep = WriteLockTests.rep
    go = WriteLockTests.go
    def test_shared_payload_and_implement_isolation(self):
        self.example()
        self.repo_cfg('[role.integrate]\nharness="claude"\nmodel="sonnet"\ncheckout="shared"\n')
        for role, expected in (("integrate", None), ("implement", "worktree")):
            code, out, err = self.go(role, role, "--route", env=T3)
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["calls"][0]["args"].get("isolation"), expected)

    def test_shared_writer_excludes_isolated_writer(self):
        self.example()
        self.repo_cfg('[role.integrate]\nharness="claude"\nmodel="sonnet"\ncheckout="shared"\n')
        d = self.root / ".sstack/steps/implement"
        d.mkdir(parents=True)
        (d / "step.toml").write_text("max_agents = 2\n")
        self.assertEqual(self.go("implement", "one", "--step", "implement", "--files", "a.py", env=T3)[0], 4)
        integrate = self.root / ".sstack/steps/integrate"
        integrate.mkdir(parents=True)
        (integrate / "step.toml").write_text("max_agents = 2\n")
        self.assertEqual(self.go("integrate", "two", "--step", "integrate", "--files", "b.py", env=T3)[0], 5)

    def test_isolated_writer_waits_for_shared_writer(self):
        self.example()
        self.repo_cfg('[role.integrate]\nharness="claude"\nmodel="sonnet"\ncheckout="shared"\n')
        for step in ("implement", "integrate"):
            d = self.root / ".sstack/steps" / step
            d.mkdir(parents=True)
            (d / "step.toml").write_text("max_agents = 2\n")
        self.assertEqual(self.go("integrate", "one", "--step", "integrate", "--files", "a.py", env=T3)[0], 4)
        self.assertEqual(self.go("implement", "two", "--step", "implement", "--files", "b.py", env=T3)[0], 5)
