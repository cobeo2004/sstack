"""Tests for docs/spec/check.md: sstack-check CLI, runner, redgreen, evidence, prose, instructions."""
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

from helpers import NO_SYMLINK, REPO, TempEnv, can_symlink
import sstack_check as C

CLI = REPO / "bin" / "sstack-check"
SECRET = "ghp_" + "A" * 36
ENV_SECRET = "ghp_" + "B" * 36


class CheckBase(TempEnv):
    def setUp(self):
        super().setUp()
        self.write(self.root, "a.txt", "hello\n")
        self.git("add", "a.txt")
        self.git("commit", "-m", "init")

    def git(self, *args):
        return self.git_at(self.root, *args)

    def git_at(self, cwd, *args):
        result = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def run_cli(self, *args, cwd=None, env=None):
        full_env = dict(os.environ)
        if env:
            full_env.update(env)
        return subprocess.run(
            [sys.executable, str(CLI), *[str(item) for item in args]],
            cwd=str(cwd or self.root),
            env=full_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

    def json_out(self, result):
        try:
            return json.loads(result.stdout)
        except ValueError as exc:
            self.fail(f"stdout is not JSON: {result.stdout!r} ({exc}); stderr={result.stderr!r}")

    def mkrun(self, rel=".sstack/runs/t1"):
        path = self.root / rel
        path.mkdir(parents=True, exist_ok=True)
        return path


class RunnerTests(CheckBase):
    def test_no_subcommand_is_setup_error(self):
        self.assertEqual(self.run_cli().returncode, 2)

    def test_missing_command_after_double_dash_is_setup_error(self):
        run = self.mkrun()
        for args in (
            ("redgreen", "red", "--run", run),
            ("evidence", "run", "--run", run),
        ):
            with self.subTest(args=args):
                self.assertEqual(self.run_cli(*args).returncode, 2)

    def test_command_after_double_dash_forbidden_elsewhere(self):
        self.write(self.root, "x.md", "hi\n")
        for args in (
            ("prose", "--before", self.root / "x.md", "--after", self.root / "x.md",
             "--", sys.executable, "-c", "pass"),
            ("instructions", "--", "AGENTS.md"),
            ("evidence", "verify", "--run", self.mkrun(), "--", "true"),
        ):
            with self.subTest(args=args):
                self.assertEqual(self.run_cli(*args).returncode, 2)

    def test_unknown_flag_is_setup_error(self):
        self.write(self.root, "x.md", "hi\n")
        for args in (
            ("--bogus",),
            ("prose", "--bogus"),
            ("prose", "--before", self.root / "x.md", "--after", self.root / "x.md", "--jso"),
        ):
            with self.subTest(args=args):
                self.assertEqual(self.run_cli(*args).returncode, 2)

    def test_timeout_must_be_finite_and_positive(self):
        run = self.mkrun()
        for value in ("0", "-1", "nan", "inf"):
            with self.subTest(value=value):
                result = self.run_cli(
                    "evidence", "run", "--run", run, "--timeout", value,
                    "--", sys.executable, "-c", "print('ok')")
                self.assertEqual(result.returncode, 2)

    def test_command_not_found_is_setup_error_and_records_nothing(self):
        run = self.mkrun()
        result = self.run_cli(
            "evidence", "run", "--run", run, "--json",
            "--", "sstack-no-such-command-xyz")
        self.assertEqual(result.returncode, 2)
        self.assertFalse((run / "evidence.jsonl").exists())

    def test_shell_metacharacters_are_literal_argv(self):
        run = self.mkrun()
        code = (
            "import sys\n"
            "want = ['$(touch X)', '; touch X', '*']\n"
            "sys.exit(0 if sys.argv[1:] == want else 1)\n"
        )
        result = self.run_cli(
            "evidence", "run", "--run", run, "--json", "--",
            sys.executable, "-c", code, "$(touch X)", "; touch X", "*")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / "X").exists())
        records = C.load_jsonl(run / "evidence.jsonl")
        self.assertEqual(records[0]["argv"][-3:], ["$(touch X)", "; touch X", "*"])

    def test_grandchild_is_killed_on_timeout(self):
        run = self.mkrun()
        pid_file = self.home / "grandchild.pid"
        code = (
            "import pathlib, subprocess, sys, time\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "pathlib.Path(sys.argv[1]).write_text(str(p.pid), encoding='utf-8')\n"
            "time.sleep(60)\n"
        )
        started = time.monotonic()
        result = self.run_cli(
            "evidence", "run", "--run", run, "--timeout", "1", "--json", "--",
            sys.executable, "-c", code, str(pid_file))
        elapsed = time.monotonic() - started
        self.assertEqual(result.returncode, 1)
        self.assertLess(elapsed, 10)
        payload = self.json_out(result)
        self.assertTrue(payload["ok"] is False)
        self.assertIn("run_id", payload)
        record = C.load_jsonl(run / "evidence.jsonl")[0]
        self.assertTrue(record["timed_out"])
        self.assertIsNone(record["exit"])
        if os.name != "nt" and pid_file.exists():
            pid = int(pid_file.read_text(encoding="utf-8").strip())
            deadline = time.monotonic() + 2
            alive = True
            while time.monotonic() < deadline:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    alive = False
                    break
                except PermissionError:
                    alive = False
                    break
                time.sleep(0.05)
            self.assertFalse(alive, f"grandchild pid {pid} survived timeout")

    def test_json_is_valid_on_pass_and_fail(self):
        run = self.mkrun()
        ok = self.run_cli(
            "evidence", "run", "--run", run, "--json", "--",
            sys.executable, "-c", "print('ok')")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        ok_json = self.json_out(ok)
        self.assertEqual(ok_json["check"], "evidence")
        self.assertTrue(ok_json["ok"])
        self.assertEqual(ok_json["exit"], 0)
        self.assertEqual(ok_json["errors"], [])
        fail = self.run_cli(
            "evidence", "run", "--run", run, "--json", "--",
            sys.executable, "-c", "import sys; sys.exit(3)")
        self.assertEqual(fail.returncode, 1)
        fail_json = self.json_out(fail)
        self.assertFalse(fail_json["ok"])
        self.assertEqual(fail_json["exit"], 1)
        self.assertTrue(fail_json["errors"])

    def test_split_argv(self):
        self.assertEqual(C.split_argv(["a", "--", "b", "--", "c"]), (["a"], ["b", "--", "c"]))
        self.assertEqual(C.split_argv(["a", "b"]), (["a", "b"], []))


class RedGreenTests(CheckBase):
    def setUp(self):
        super().setUp()
        self.run = self.mkrun()

    def test_appendix_c_classifier_cases(self):
        zero_cases = [
            "Ran 0 tests in 0.000s\nNO TESTS RAN\n",
            "collected 0 items\n",
            "running 0 tests\n",
            "? x/y [no test files]\n",
            "ok x/z 0.01s [no tests to run]\n",
            "No tests found, nothing to do\n",
            "No test files found, nothing to do\n",
        ]
        for text in zero_cases:
            with self.subTest(zero=text):
                self.assertTrue(C.classify(text)["zero"])
        not_zero = [
            "running 3 tests\nrunning 0 tests\n",
            "? x/y [no test files]\nok x/z 0.01s\n",
            "Ran 5 tests in 0.1s\n",
            "output with no count\n",
        ]
        for text in not_zero:
            with self.subTest(not_zero=text):
                self.assertFalse(C.classify(text)["zero"])
        wrong_cases = [
            ("ImportError: no x\n", "ImportError"),
            ("E   NameError: name 'x'\n", "NameError"),
            ("SyntaxError: invalid\n", "SyntaxError"),
            ("my.mod.ImportError: x\n", "ImportError"),
            ("FAILED t.py::a - NameError: name\n", "NameError"),
            ("ERROR t.py - ModuleNotFoundError: No\n", "ModuleNotFoundError"),
            ("IndentationError: bad\n", "IndentationError"),
        ]
        for text, expected in wrong_cases:
            with self.subTest(wrong=text):
                self.assertEqual(C.classify(text)["wrong"], expected)
        valid_red = [
            "AssertionError: NameError not raised\n",
            "AssertionError: 'NameError: x' != 'y'\n",
            "KeyError: 'ImportError'\n",
        ]
        for text in valid_red:
            with self.subTest(valid=text):
                self.assertIsNone(C.classify(text)["wrong"])

    def test_real_red_then_green_on_unittest_file(self):
        self.write(self.root, "mod.py", "def add(a, b):\n    return 0\n")
        self.write(self.root, "test_sample.py",
                   "import unittest, mod\n\n"
                   "class T(unittest.TestCase):\n"
                   "    def test_add(self):\n"
                   "        self.assertEqual(mod.add(2, 3), 5)\n")
        cmd = (sys.executable, "-m", "unittest", "test_sample")
        red = self.run_cli("redgreen", "red", "--run", self.run, "--", *cmd)
        self.assertEqual(red.returncode, 0, red.stdout + red.stderr)
        self.assertTrue((self.run / "redgreen.jsonl").exists())
        self.write(self.root, "mod.py", "def add(a, b):\n    return a + b\n")
        green = self.run_cli("redgreen", "green", "--run", self.run, "--", *cmd)
        self.assertEqual(green.returncode, 0, green.stdout + green.stderr)

    def test_red_exit_zero_fails(self):
        result = self.run_cli(
            "redgreen", "red", "--run", self.run, "--",
            sys.executable, "-c", "print('Ran 1 test in 0.1s')")
        self.assertEqual(result.returncode, 1)
        self.assertIn("the test passed before the change", result.stdout)
        self.assertFalse((self.run / "redgreen.jsonl").exists())

    def test_red_zero_tests_fails(self):
        result = self.run_cli(
            "redgreen", "red", "--run", self.run, "--",
            sys.executable, "-c",
            "import sys; print('Ran 0 tests in 0.000s'); print('NO TESTS RAN'); sys.exit(1)")
        self.assertEqual(result.returncode, 1)
        self.assertIn("zero tests", result.stdout)
        self.assertFalse((self.run / "redgreen.jsonl").exists())

    def test_red_wrong_reasons_fail(self):
        for name in ("SyntaxError", "IndentationError", "ImportError",
                     "ModuleNotFoundError", "NameError"):
            with self.subTest(name=name):
                result = self.run_cli(
                    "redgreen", "red", "--run", self.run, "--",
                    sys.executable, "-c",
                    f"import sys; print('{name}: no x'); sys.exit(1)")
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"failed with {name}, not the missing behaviour", result.stdout)

    def test_assertion_message_mentioning_nameerror_is_valid_red(self):
        result = self.run_cli(
            "redgreen", "red", "--run", self.run, "--",
            sys.executable, "-c", "raise AssertionError('NameError not raised')")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        records = C.load_jsonl(self.run / "redgreen.jsonl", kind="redgreen")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["exit"], 1)

    def test_red_timeout_fails(self):
        result = self.run_cli(
            "redgreen", "red", "--run", self.run, "--timeout", "0.5", "--",
            sys.executable, "-c", "import time; time.sleep(30)")
        self.assertEqual(result.returncode, 1)
        self.assertIn("timed out", result.stdout)

    def test_green_requires_exact_argv_and_does_not_run_otherwise(self):
        red = self.run_cli(
            "redgreen", "red", "--run", self.run, "--",
            sys.executable, "-c", "import sys; print('AssertionError'); sys.exit(1)")
        self.assertEqual(red.returncode, 0, red.stdout + red.stderr)
        marker = self.home / "changed-argv-ran"
        changed = (
            "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('x', encoding='utf-8')"
        )
        green = self.run_cli(
            "redgreen", "green", "--run", self.run, "--",
            sys.executable, "-c", changed, str(marker))
        self.assertEqual(green.returncode, 1)
        self.assertIn("no red run for this exact command", green.stdout)
        self.assertFalse(marker.exists())

    def test_green_with_zero_tests_fails(self):
        marker = self.home / "pass.flag"
        code = (
            "import pathlib, sys\n"
            "if pathlib.Path(sys.argv[1]).exists():\n"
            "    print('Ran 0 tests in 0.000s')\n"
            "else:\n"
            "    print('AssertionError: not implemented')\n"
            "    sys.exit(1)\n"
        )
        cmd = (sys.executable, "-c", code, str(marker))
        red = self.run_cli("redgreen", "red", "--run", self.run, "--", *cmd)
        self.assertEqual(red.returncode, 0, red.stdout + red.stderr)
        marker.write_text("yes", encoding="utf-8")
        green = self.run_cli("redgreen", "green", "--run", self.run, "--", *cmd)
        self.assertEqual(green.returncode, 1)
        self.assertIn("zero tests", green.stdout)

    def test_corrupt_redgreen_log_fails_closed_before_running(self):
        log = self.run / "redgreen.jsonl"
        log.write_text("{bad\n", encoding="utf-8")
        marker = self.home / "should-not-run"
        result = self.run_cli(
            "redgreen", "red", "--run", self.run, "--",
            sys.executable, "-c",
            "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('x', encoding='utf-8')",
            str(marker))
        self.assertEqual(result.returncode, 1)
        self.assertIn("redgreen.jsonl line 1", result.stdout)
        self.assertFalse(marker.exists())

    @unittest.skipUnless(can_symlink(), NO_SYMLINK)
    def test_symlinked_redgreen_log_is_setup_error(self):
        target = self.home / "elsewhere-redgreen.jsonl"
        target.write_text("", encoding="utf-8")
        log = self.run / "redgreen.jsonl"
        command = (sys.executable, "-c", "import sys; sys.exit(1)")
        for mode in ("red", "green"):
            with self.subTest(mode=mode):
                if os.path.lexists(log):
                    log.unlink()
                log.symlink_to(target)
                result = self.run_cli("redgreen", mode, "--run", self.run, "--", *command)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(target.read_text(encoding="utf-8"), "")


class EvidenceTests(CheckBase):
    def run_evidence(self, run, *command, timeout=None, partial=None, env=None):
        args = ["evidence", "run", "--run", run, "--json"]
        if timeout is not None:
            args += ["--timeout", str(timeout)]
        if partial is not None:
            args += ["--partial", partial]
        args += ["--", *command]
        return self.run_cli(*args, env=env)

    def claim(self, run, claim_id, text="ok", status="verified", cites=(), not_verified=None):
        args = ["evidence", "claim", "--run", run, "--id", claim_id,
                "--text", text, "--status", status]
        for cite in cites:
            args += ["--cites", cite]
        if not_verified is not None:
            args += ["--not-verified", not_verified]
        return self.run_cli(*args)

    def new_run(self, run, *command, timeout=None, partial=None):
        result = self.run_evidence(run, *(command or (sys.executable, "-c", "print('ok')")),
                                   timeout=timeout, partial=partial)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = self.json_out(result)
        return payload["run_id"]

    def run_and_claim(self, run):
        rid = self.new_run(run)
        claimed = self.claim(run, "C1", "prints ok", "verified", [rid])
        self.assertEqual(claimed.returncode, 0, claimed.stdout + claimed.stderr)
        verified = self.run_cli("evidence", "verify", "--run", run, "--json")
        self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
        return rid

    def test_happy_path(self):
        run = self.mkrun()
        rid = self.new_run(run)
        self.assertTrue(rid.startswith("r-"))
        claim = self.run_cli(
            "evidence", "claim", "--run", run, "--id", "C1", "--text", "prints ok",
            "--status", "verified", "--cites", rid, "--json")
        self.assertEqual(claim.returncode, 0, claim.stdout + claim.stderr)
        verify = self.run_cli("evidence", "verify", "--run", run, "--json")
        self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)
        payload = self.json_out(verify)
        self.assertEqual(payload["summary"], "1 claim(s), 1 run(s)")
        self.assertEqual(payload["errors"], [])

    def test_failed_run_cannot_support_verified_claim(self):
        run = self.mkrun()
        result = self.run_evidence(
            run, sys.executable, "-c", "import sys; sys.exit(3)")
        self.assertEqual(result.returncode, 1)
        rid = self.json_out(result)["run_id"]
        claim = self.claim(run, "C1", "should fail", "verified", [rid])
        self.assertEqual(claim.returncode, 1)
        lines = C.load_jsonl(run / "evidence.jsonl")
        self.assertEqual(len(lines), 1)

    def test_timed_out_run_cannot_support_verified_claim(self):
        run = self.mkrun()
        result = self.run_evidence(
            run, sys.executable, "-c", "import time; time.sleep(30)", timeout=0.5)
        self.assertEqual(result.returncode, 1)
        rid = self.json_out(result)["run_id"]
        record = C.load_jsonl(run / "evidence.jsonl")[0]
        self.assertTrue(record["timed_out"])
        claim = self.claim(run, "C1", "timed out", "verified", [rid])
        self.assertEqual(claim.returncode, 1)
        self.assertIn("timed out", claim.stdout)

    def test_partial_run_and_not_verified_rules(self):
        run = self.mkrun()
        rid = self.new_run(run, sys.executable, "-c", "print('ok')", partial="smoke only")
        record = C.load_jsonl(run / "evidence.jsonl")[0]
        self.assertEqual(record["scope"], "partial")
        self.assertEqual(record["why"], "smoke only")
        bad_verified = self.claim(run, "C1", "partial run", "verified", [rid])
        self.assertEqual(bad_verified.returncode, 1)
        self.assertIn("partial", bad_verified.stdout)
        no_reason = self.claim(run, "C1", "partial", "partial")
        self.assertEqual(no_reason.returncode, 1)
        partial = self.claim(run, "C1", "partial", "partial", not_verified="only smoke")
        self.assertEqual(partial.returncode, 0, partial.stdout + partial.stderr)
        not_verified = self.claim(run, "C2", "n/a", "not_verified", not_verified="not run")
        self.assertEqual(not_verified.returncode, 0, not_verified.stdout + not_verified.stderr)

    def test_empty_partial_reason_exits_2_and_records_nothing(self):
        run = self.mkrun()
        for reason in ("", "   "):
            with self.subTest(reason=reason):
                result = self.run_evidence(
                    run, sys.executable, "-c", "print('ok')", partial=reason)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertFalse((run / "evidence.jsonl").exists())

    def test_missing_and_uncited_runs(self):
        run = self.mkrun()
        no_cite = self.claim(run, "C1", "uncited", "verified")
        self.assertEqual(no_cite.returncode, 1)
        self.assertIn("at least one --cites", no_cite.stdout)
        rid = self.new_run(run)
        missing = self.claim(run, "C2", "missing", "verified", ["r-deadbeef"])
        self.assertEqual(missing.returncode, 1)
        self.assertIn("not found", missing.stdout)
        self.assertEqual(len(C.load_jsonl(run / "evidence.jsonl")), 1)
        self.assertTrue(rid.startswith("r-"))

    def test_edit_makes_run_stale(self):
        run = self.mkrun()
        self.run_and_claim(run)
        self.write(self.root, "a.txt", "changed\n")
        verify = self.run_cli("evidence", "verify", "--run", run, "--json")
        self.assertEqual(verify.returncode, 1)
        self.assertIn("stale: the repo changed since", verify.stdout)
        self.assertIn("claim C1", verify.stdout)

    def test_new_untracked_file_makes_run_stale(self):
        run = self.mkrun()
        self.run_and_claim(run)
        self.write(self.root, "new.txt", "new\n")
        verify = self.run_cli("evidence", "verify", "--run", run, "--json")
        self.assertEqual(verify.returncode, 1)
        self.assertIn("stale: the repo changed since", verify.stdout)

    def test_deleted_file_makes_run_stale(self):
        run = self.mkrun()
        self.run_and_claim(run)
        (self.root / "a.txt").unlink()
        verify = self.run_cli("evidence", "verify", "--run", run, "--json")
        self.assertEqual(verify.returncode, 1)
        self.assertIn("stale: the repo changed since", verify.stdout)

    @unittest.skipIf(os.name == "nt", "backslash is a path separator on Windows")
    def test_backslash_filename_edit_makes_run_stale(self):
        run = self.mkrun()
        name = "config\\test.txt"
        self.write(self.root, name, "one\n")
        self.run_and_claim(run)
        self.write(self.root, name, "two\n")
        verify = self.run_cli("evidence", "verify", "--run", run, "--json")
        self.assertEqual(verify.returncode, 1)
        self.assertIn("stale: the repo changed since", verify.stdout)

    def test_staged_rename_with_restored_source_makes_run_stale(self):
        self.write(self.root, "a.py", "x = 1\n")
        self.git("add", "a.py")
        self.git("commit", "-m", "add a")
        run = self.mkrun()
        self.git("mv", "a.py", "b.py")
        self.run_and_claim(run)
        self.git("checkout", "HEAD", "--", "a.py")
        verify = self.run_cli("evidence", "verify", "--run", run, "--json")
        self.assertEqual(verify.returncode, 1)
        self.assertIn("stale: the repo changed since", verify.stdout)

    def test_nested_git_repo_edit_makes_run_stale(self):
        nested = self.root / "nested"
        nested.mkdir()
        self.git_at(nested, "init", "-q")
        self.write(nested, "f.txt", "one\n")
        self.git_at(nested, "add", "f.txt")
        self.git_at(nested, "commit", "-q", "-m", "init")
        run = self.mkrun()
        self.run_and_claim(run)
        self.write(nested, "f.txt", "two\n")
        verify = self.run_cli("evidence", "verify", "--run", run, "--json")
        self.assertEqual(verify.returncode, 1)
        self.assertIn("stale: the repo changed since", verify.stdout)

    @unittest.skipIf(os.name == "nt", "chmod executable bit is POSIX")
    def test_chmod_makes_run_stale(self):
        run = self.mkrun()
        self.run_and_claim(run)
        (self.root / "a.txt").chmod(0o755)
        verify = self.run_cli("evidence", "verify", "--run", run, "--json")
        self.assertEqual(verify.returncode, 1)
        self.assertIn("stale: the repo changed since", verify.stdout)

    def test_commit_makes_run_stale(self):
        run = self.mkrun()
        self.run_and_claim(run)
        self.write(self.root, "a.txt", "committed change\n")
        self.git("add", "a.txt")
        self.git("commit", "-m", "change")
        verify = self.run_cli("evidence", "verify", "--run", run, "--json")
        self.assertEqual(verify.returncode, 1)
        self.assertIn("stale: the repo changed since", verify.stdout)

    def test_appending_evidence_does_not_self_invalidate(self):
        run = self.mkrun()
        self.run_and_claim(run)
        self.new_run(run, sys.executable, "-c", "print('second')")
        self.claim(run, "C2", "partial", "partial", not_verified="just a note")
        verify = self.run_cli("evidence", "verify", "--run", run, "--json")
        self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)

    def test_rerun_and_reclaim_same_id_recovers(self):
        run = self.mkrun()
        self.run_and_claim(run)
        self.write(self.root, "a.txt", "changed\n")
        stale = self.run_cli("evidence", "verify", "--run", run, "--json")
        self.assertEqual(stale.returncode, 1)
        new_id = self.new_run(run)
        reclaimed = self.claim(run, "C1", "fresh run", "verified", [new_id])
        self.assertEqual(reclaimed.returncode, 0, reclaimed.stdout + reclaimed.stderr)
        verify = self.run_cli("evidence", "verify", "--run", run, "--json")
        self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)

    def test_command_that_edits_tree_cannot_support_verified(self):
        run = self.mkrun()
        result = self.run_evidence(
            run, sys.executable, "-c",
            "open('changed.txt', 'w', encoding='utf-8').write('x')")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        rid = self.json_out(result)["run_id"]
        record = C.load_jsonl(run / "evidence.jsonl")[0]
        self.assertNotEqual(record["tree"], record["tree_after"])
        claim = self.claim(run, "C1", "edits tree", "verified", [rid])
        self.assertEqual(claim.returncode, 1)
        self.assertIn("the command changed the tree; run it again", claim.stdout)
        self.assertEqual(len(C.load_jsonl(run / "evidence.jsonl")), 1)

    def test_corrupt_logs_fail_closed_naming_the_line(self):
        base_run = self.mkrun(".sstack/runs/base")
        self.new_run(base_run)
        valid_line = (base_run / "evidence.jsonl").read_bytes()
        cases = {
            "truncated": valid_line + b'{"v":1',
            "blank": valid_line + b"\n",
            "badjson": valid_line + b"{bad\n",
            "unknowntype": valid_line + b'{"v":1,"type":"bogus"}\n',
            "badutf8": valid_line + b"\xff\xfe\n",
            "duplicate": valid_line + valid_line,
        }
        for name, data in cases.items():
            with self.subTest(case=name):
                run = self.mkrun(f".sstack/runs/corrupt-{name}")
                (run / "evidence.jsonl").write_bytes(data)
                verify = self.run_cli("evidence", "verify", "--run", run)
                self.assertEqual(verify.returncode, 1)
                self.assertIn("evidence.jsonl line 2", verify.stdout)

    def test_nonstandard_json_and_surrogates_fail_closed(self):
        base_run = self.mkrun(".sstack/runs/base-hardening")
        self.new_run(base_run)
        valid_line = (base_run / "evidence.jsonl").read_bytes()
        cases = {
            "nan": (
                b'{"v":1,"type":"run","id":"r-bad","ts":"t","argv":[],"cwd":".",'
                b'"exit":0,"timed_out":false,"secs":NaN,"scope":"full","why":"",'
                b'"tree":"x","tree_after":"x"}\n'),
            "deep": b"[" * 200000 + b"\n",
            "surrogate-id": (
                b'{"v":1,"type":"claim","id":"\\udcff","ts":"t","text":"x",'
                b'"status":"partial","cites":[],"not_verified":"n"}\n'),
            "surrogate-text": (
                b'{"v":1,"type":"claim","id":"c1","ts":"t","text":"\\udcff",'
                b'"status":"partial","cites":[],"not_verified":"n"}\n'),
        }
        for name, bad in cases.items():
            with self.subTest(case=name):
                run = self.mkrun(f".sstack/runs/hardening-{name}")
                (run / "evidence.jsonl").write_bytes(valid_line + bad)
                with self.assertRaises(C.CorruptLog):
                    C.evidence_errors(self.root, run)
                verify = self.run_cli("evidence", "verify", "--run", run)
                self.assertEqual(verify.returncode, 1)
                self.assertIn("FAIL evidence: evidence.jsonl line 2", verify.stdout)
                self.assertNotIn("Traceback", verify.stderr)
                import sstack_gate as G
                errs, label = G._evidence_log(self.root, run)
                self.assertEqual(label, "FAIL")
                self.assertTrue(
                    errs and errs[0].startswith("evidence-log: evidence.jsonl line 2"))

    def test_corrupt_log_blocks_run_and_claim(self):
        run = self.mkrun()
        log = run / "evidence.jsonl"
        log.write_text("{bad\n", encoding="utf-8")
        before = log.read_bytes()
        marker = self.home / "corrupt-should-not-run"
        result = self.run_evidence(
            run, sys.executable, "-c",
            "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('x', encoding='utf-8')",
            str(marker))
        self.assertEqual(result.returncode, 1)
        self.assertFalse(marker.exists())
        claim = self.claim(run, "C1", "x", "partial", not_verified="reason")
        self.assertEqual(claim.returncode, 1)
        self.assertEqual(log.read_bytes(), before)

    def test_eight_concurrent_runs_append_unique_parseable_lines(self):
        run = self.mkrun()
        procs = [
            subprocess.Popen(
                [sys.executable, str(CLI), "evidence", "run", "--run", str(run), "--",
                 sys.executable, "-c", "import time; time.sleep(0.05)"],
                cwd=str(self.root), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8")
            for _ in range(8)
        ]
        for proc in procs:
            _out, err = proc.communicate(timeout=30)
            self.assertEqual(proc.returncode, 0, err)
        records = C.load_jsonl(run / "evidence.jsonl")
        self.assertEqual(len(records), 8)
        self.assertEqual(len({rec["id"] for rec in records}), 8)
        self.assertTrue(all(rec["type"] == "run" for rec in records))

    def test_secret_in_argv_exits_2_without_echoing_or_recording(self):
        run = self.mkrun()
        result = self.run_evidence(run, sys.executable, "-c", "print('ok')", SECRET)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn(SECRET, result.stdout + result.stderr)
        self.assertIn("secret-shaped", result.stderr)
        log = run / "evidence.jsonl"
        if log.exists():
            self.assertNotIn(SECRET, log.read_text(encoding="utf-8"))
        else:
            self.assertFalse(log.exists())

    def test_secret_in_claim_text_exits_2_without_appending(self):
        run = self.mkrun()
        rid = self.new_run(run)
        before = (run / "evidence.jsonl").read_bytes()
        result = self.claim(run, "C1", f"token {SECRET}", "verified", [rid])
        self.assertEqual(result.returncode, 2)
        self.assertNotIn(SECRET, result.stdout + result.stderr)
        self.assertEqual((run / "evidence.jsonl").read_bytes(), before)
        result_id = self.claim(run, SECRET, "ok", "partial", not_verified="reason")
        self.assertEqual(result_id.returncode, 2)
        self.assertNotIn(SECRET, result_id.stdout + result_id.stderr)
        self.assertEqual((run / "evidence.jsonl").read_bytes(), before)

    def test_child_printed_secret_is_redacted_in_stderr_tail(self):
        run = self.mkrun()
        env = {"TEST_LEAK_TOKEN": SECRET}
        result = self.run_evidence(
            run, sys.executable, "-c",
            "import os; print(os.environ['TEST_LEAK_TOKEN'])", env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn(SECRET, result.stdout)
        self.assertNotIn(SECRET, result.stderr)
        self.assertIn("[REDACTED:", result.stderr)
        log_text = (run / "evidence.jsonl").read_text(encoding="utf-8")
        self.assertNotIn(SECRET, log_text)
        self.assertNotIn("REDACTED", log_text)

    def test_env_secret_never_appears_in_file(self):
        run = self.mkrun()
        env = {"TEST_ENV_SECRET": ENV_SECRET}
        result = self.run_evidence(
            run, sys.executable, "-c", "print('ok')", env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        log_text = (run / "evidence.jsonl").read_text(encoding="utf-8")
        self.assertNotIn(ENV_SECRET, log_text)
        self.assertNotIn("TEST_ENV_SECRET", log_text)

    def test_verify_missing_log_is_setup_error(self):
        run = self.mkrun()
        result = self.run_cli("evidence", "verify", "--run", run)
        self.assertEqual(result.returncode, 2)

    @unittest.skipUnless(can_symlink(), NO_SYMLINK)
    def test_symlinked_evidence_log_is_setup_error(self):
        run = self.mkrun()
        target = self.home / "elsewhere.jsonl"
        target.write_text("", encoding="utf-8")
        (run / "evidence.jsonl").symlink_to(target)
        result = self.run_cli("evidence", "verify", "--run", run)
        self.assertEqual(result.returncode, 2)

    def test_run_dir_inside_repo_but_not_under_runs_is_setup_error(self):
        bad = self.root / "not-a-run-dir"
        bad.mkdir()
        result = self.run_evidence(bad, sys.executable, "-c", "print('ok')")
        self.assertEqual(result.returncode, 2)
        self.assertFalse((bad / "evidence.jsonl").exists())

    def test_run_dir_outside_repo_is_allowed(self):
        outside = self.home / "outside-run"
        outside.mkdir()
        rid = self.new_run(outside)
        self.assertTrue(rid.startswith("r-"))


class ProseTests(CheckBase):
    def prose(self, before, after, *extra):
        bp = self.write(self.root, "before.md", before)
        ap = self.write(self.root, "after.md", after)
        return self.run_cli("prose", "--before", bp, "--after", ap, *extra)

    def test_identical_text_passes(self):
        result = self.prose("Took 5 ms.\n", "Took 5 ms.\n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(result.stdout.startswith("PASS prose:"))

    def test_dropped_number_and_unit_normalization(self):
        cases = [
            ("Took 1200 ms.", "Took a while.", 1, "dropped number: 1200 ms"),
            ("Took 1,200 ms.", "Took 1200ms.", 0, ""),
            ("Took 5 ms.", "Took 5 s.", 1, "dropped number: 5 ms"),
            ("Version v1.2.3.", "Version v1.2.4.", 1, "dropped number: v1.2.3"),
        ]
        for before, after, code, needle in cases:
            with self.subTest(before=before, after=after):
                result = self.prose(before, after)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                if needle:
                    self.assertIn(needle, result.stdout)

    def test_dropped_link(self):
        cases = [
            ("See [docs](https://example.com/x).", "See docs."),
            ("See [g](docs/guide/foo.md).", "See guide."),
        ]
        for before, after in cases:
            with self.subTest(before=before):
                result = self.prose(before, after)
                self.assertEqual(result.returncode, 1)
                self.assertIn("dropped link:", result.stdout)

    def test_dropped_code(self):
        result = self.prose("Run `npm test` now.", "Run tests now.")
        self.assertEqual(result.returncode, 1)
        self.assertIn("dropped code: npm test", result.stdout)

    def test_dropped_file(self):
        result = self.prose("Edit src/app.py now.", "Edit the file now.")
        self.assertEqual(result.returncode, 1)
        self.assertIn("dropped file: src/app.py", result.stdout)

    def test_dropped_absolute_filename(self):
        result = self.prose("Edit /etc/app/config.toml now.", "Edit the file now.")
        self.assertEqual(result.returncode, 1)
        self.assertIn("dropped file: /etc/app/config.toml", result.stdout)

    def test_changed_number_and_filename_suffixes_fail(self):
        cases = [
            ("Took 200 ms.", "Took 1,200 ms.", "dropped number: 200 ms"),
            ("Took 5 ms.", "Took 3.5 ms.", "dropped number: 5 ms"),
            ("Count 5.", "Count 3.5.", "dropped number: 5"),
            ("Count 5.", "Count -5.", "dropped number: 5"),
            ("Edit cfg.toml now.", "Edit old-cfg.toml now.", "dropped file: cfg.toml"),
        ]
        for before, after, needle in cases:
            with self.subTest(before=before, after=after):
                result = self.prose(before, after)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(needle, result.stdout)

    def test_comma_grouped_number_to_compact_unit_still_passes(self):
        result = self.prose("Took 1,200 ms.", "Took 1200ms.")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_caveat_reworded_passes_and_removed_fails(self):
        reworded = self.prose("Works; not tested on Windows.", "Works; not verified on Windows.")
        self.assertEqual(reworded.returncode, 0, reworded.stdout + reworded.stderr)
        removed = self.prose("Works; not tested on Windows.", "Works.")
        self.assertEqual(removed.returncode, 1)
        self.assertIn("dropped caveat (negation)", removed.stdout)

    def test_numbers_inside_fence_are_ignored(self):
        result = self.prose("Text.\n```python\nx = 42\n```\n", "Text.\n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_content_moved_into_fence_is_kept(self):
        before = "Took 42 ms and see docs/a.md."
        after = "Took\n```\n42 ms and see docs/a.md.\n```\n"
        result = self.prose(before, after)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_filler_warns_with_exit_zero(self):
        result = self.prose("Took 5 ms.", "Took 5 ms.\nI hope this helps.\n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("WARN line 2: I hope this helps", result.stdout)
        fenced = self.prose("Took 5 ms.", "Took 5 ms.\n```\nin order to\n```\n")
        self.assertEqual(fenced.returncode, 0, fenced.stdout + fenced.stderr)
        self.assertNotIn("WARN line", fenced.stdout)

    def test_missing_and_non_utf8_files_exit_2(self):
        missing = self.run_cli(
            "prose", "--before", self.root / "missing.md", "--after", self.root / "after.md")
        self.assertEqual(missing.returncode, 2)
        bp = self.write(self.root, "before.md", "Took 5 ms.\n")
        bad = self.root / "bad.md"
        bad.write_bytes(b"\xff\xfe")
        result = self.run_cli("prose", "--before", bp, "--after", bad)
        self.assertEqual(result.returncode, 2)


class InstructionsTests(CheckBase):
    def test_201_lines_fails(self):
        lines = ["Run `python3 -m unittest`."] + ["text"] * 200
        path = self.write(self.root, "AGENTS.md", "\n".join(lines) + "\n")
        result = self.run_cli("instructions")
        self.assertEqual(result.returncode, 1)
        self.assertIn("AGENTS.md:201: exceeds 200 lines (201)", result.stdout)
        self.assertEqual(C.lint_instructions(self.root, [path])[1][0],
                         "AGENTS.md:201: exceeds 200 lines (201)")

    def test_12289_bytes_fails(self):
        path = self.write(self.root, "big.md", "a" * 12289)
        result = self.run_cli("instructions", path)
        self.assertEqual(result.returncode, 1)
        self.assertIn("big.md:1: exceeds 12288 bytes (12289)", result.stdout)

    def test_command_only_in_bottom_half_of_60_line_file_fails(self):
        lines = ["text"] * 60
        lines[49] = "Run `python3 -m unittest`."
        path = self.write(self.root, "LONG.md", "\n".join(lines) + "\n")
        result = self.run_cli("instructions", path)
        self.assertEqual(result.returncode, 1)
        self.assertIn("LONG.md:1: no command in the top half", result.stdout)

    def test_command_in_top_half_passes(self):
        lines = ["Run `python3 -m unittest`."] + ["text"] * 59
        path = self.write(self.root, "TOP.md", "\n".join(lines) + "\n")
        result = self.run_cli("instructions", path)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        sh_lines = ["```sh", "python3 -m unittest", "```"] + ["text"] * 57
        sh_path = self.write(self.root, "TOP2.md", "\n".join(sh_lines) + "\n")
        result2 = self.run_cli("instructions", sh_path)
        self.assertEqual(result2.returncode, 0, result2.stdout + result2.stderr)

    def test_shell_fence_opening_after_top_half_fails(self):
        lines = ["text"] * 60
        lines[29] = "```sh"
        lines[30] = "python3 -m unittest"
        lines[31] = "```"
        path = self.write(self.root, "FENCE.md", "\n".join(lines) + "\n")
        result = self.run_cli("instructions", path)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FENCE.md:1: no command in the top half", result.stdout)

    def test_short_file_skips_command_check(self):
        path = self.write(self.root, "SHORT.md", "\n".join(["text"] * 40) + "\n")
        result = self.run_cli("instructions", path)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_stale_link_and_stale_script_fail(self):
        path = self.write(
            self.root, "STALE.md",
            "[guide](docs/missing.md)\nRun `scripts/check.sh`.\n")
        result = self.run_cli("instructions", path)
        self.assertEqual(result.returncode, 1)
        self.assertIn("STALE.md:1: path not found: docs/missing.md", result.stdout)
        self.assertIn("STALE.md:2: path not found: scripts/check.sh", result.stdout)

    def test_path_skip_rules(self):
        self.write(self.root, ".gitignore", "ignored/\n")
        self.git("add", ".gitignore")
        self.git("commit", "-m", "ignore")
        text = "\n".join([
            "Branch `origin/main`",
            "[site](https://example.com/a/b)",
            "[glob](docs/*.md)",
            "[env](.env.local)",
            "Never commit docs/never-here.md",
            "do not edit docs/do-not-edit.md",
            "don't touch docs/dont-touch.md",
            "[ignored](ignored/missing.txt) sstack-check: ignore",
            "[gitignored](ignored/missing2.txt)",
            "[existing](a.txt)",
        ]) + "\n"
        path = self.write(self.root, "SKIPS.md", text)
        result = self.run_cli("instructions", path)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_remote_and_encoded_paths_are_skipped(self):
        self.write(self.root, "docs/my guide.md", "hello\n")
        text = "\n".join([
            "[mail](mailto:team@example.com)",
            "Run `git@github.com:org/repo.git`.",
            "Install `golang.org/x/tools/gopls@v0.16.1`.",
            "Pull `ghcr.io/org/app:1.2.3`.",
            "[g](docs/my%20guide.md)",
        ]) + "\n"
        path = self.write(self.root, "REFS.md", text)
        result = self.run_cli("instructions", path)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_undated_vs_dated_pitfall(self):
        undated = self.write(
            self.root, "UNDATED.md",
            "# Pitfalls\n- broke\n- fixed 2026-12\n")
        result = self.run_cli("instructions", undated)
        self.assertEqual(result.returncode, 1)
        self.assertIn("UNDATED.md:2: pitfall bullet has no date", result.stdout)
        dated = self.write(
            self.root, "DATED.md",
            "# Pitfalls\n- broke 2026-12\n- fixed 2026-12-17\n  - nested undated\n")
        result2 = self.run_cli("instructions", dated)
        self.assertEqual(result2.returncode, 0, result2.stdout + result2.stderr)

    @unittest.skipUnless(can_symlink(), NO_SYMLINK)
    def test_claude_symlink_is_checked_once(self):
        agents = self.write(self.root, "AGENTS.md", "[x](missing.md)\n")
        (self.root / "CLAUDE.md").symlink_to(agents)
        checked, problems = C.lint_instructions(self.root)
        self.assertEqual(checked, ["AGENTS.md"])
        self.assertEqual(len(problems), 1)
        self.assertIn("path not found: missing.md", problems[0])

    def test_repo_agents_passes(self):
        checked, problems = C.lint_instructions(REPO)
        self.assertEqual(problems, [])
        self.assertEqual(checked, ["AGENTS.md"])
        result = self.run_cli("instructions", "--json", cwd=REPO)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.json_out(result)["checked"], ["AGENTS.md"])

    def test_no_instruction_files_passes(self):
        result = self.run_cli("instructions", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = self.json_out(result)
        self.assertEqual(payload["summary"], "no instruction files")
        self.assertEqual(payload["checked"], [])

    def test_bad_utf8_exit_2(self):
        path = self.root / "BAD.md"
        path.write_bytes(b"\xff\xfe")
        result = self.run_cli("instructions", path)
        self.assertEqual(result.returncode, 2)
        default = self.root / "AGENTS.md"
        default.write_bytes(b"\xff\xfe")
        result2 = self.run_cli("instructions")
        self.assertEqual(result2.returncode, 2)

    def test_missing_explicit_file_exit_2(self):
        result = self.run_cli("instructions", "missing-instructions.md")
        self.assertEqual(result.returncode, 2)

    def test_ignored_path_is_skipped_without_git_commit(self):
        self.write(self.root, ".gitignore", "build/\n")
        path = self.write(self.root, "IGN.md", "[out](build/out.txt)\n")
        result = self.run_cli("instructions", path)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class RoundTwoRegressionTests(CheckBase):
    @unittest.skipIf(os.name == "nt", "carriage returns are invalid in Windows filenames")
    def test_carriage_return_filename_edit_makes_run_stale(self):
        run_dir = self.root / ".sstack/runs/demo"
        run_dir.mkdir(parents=True)
        target = self.root / "file\rname"
        target.write_text("first\n", encoding="utf-8")
        run_res = self.run_cli("evidence", "run", "--run", run_dir, "--json", "--",
                               sys.executable, "-c", "pass")
        self.assertEqual(run_res.returncode, 0, run_res.stdout + run_res.stderr)
        rid = self.json_out(run_res)["run_id"]
        claim = self.run_cli("evidence", "claim", "--run", run_dir, "--id", "C1",
                             "--text", "ok", "--status", "verified", "--cites", rid)
        self.assertEqual(claim.returncode, 0, claim.stdout + claim.stderr)
        target.write_text("second\n", encoding="utf-8")
        verify = self.run_cli("evidence", "verify", "--run", run_dir)
        self.assertEqual(verify.returncode, 1, verify.stdout + verify.stderr)
        self.assertIn("stale", verify.stdout)

    def test_staged_blob_change_with_same_status_changes_fingerprint(self):
        target = self.root / "f.txt"
        fps = []
        for staged in ("A\n", "C\n"):
            target.write_text(staged, encoding="utf-8")
            subprocess.run(["git", "-C", str(self.root), "add", "f.txt"],
                           check=True, capture_output=True)
            target.write_text("B\n", encoding="utf-8")
            fps.append(C.fingerprint(self.root))
        self.assertNotEqual(fps[0], fps[1])

    def test_prose_fraction_suffix_does_not_mask_dropped_number(self):
        before = self.write(self.root, "b.md", "Took 200 ms.\n")
        after = self.write(self.root, "a.md", "Use `1/200 ms` instead.\n")
        result = self.run_cli("prose", "--before", before, "--after", after)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("dropped number: 200 ms", result.stdout)

    def test_instructions_percent_encoded_hash_in_link(self):
        self.write(self.root, "docs/a#b.md", "# hash file\n")
        path = self.write(self.root, "AGENTS.md", "[guide](docs/a%23b.md)\n")
        result = self.run_cli("instructions", path)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
