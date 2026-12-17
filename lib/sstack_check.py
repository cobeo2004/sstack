"""Deterministic checks (docs/spec/check.md): redgreen, evidence, prose and instructions."""
import argparse
import hashlib
import json
import math
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.parse
from pathlib import Path

import sstack_ade as A
import sstack_dispatch as D
from sstack_config import git_root


class SetupError(Exception):
    """Usage or setup error: exit 2, record nothing."""


class CorruptLog(Exception):
    """A JSONL log is corrupt: exit 1, fail closed."""

    def __init__(self, line_no: int, why: str, file_name: str = "evidence.jsonl"):
        self.line_no = line_no
        self.why = why
        self.file_name = file_name
        super().__init__(f"{file_name} line {line_no}: {why}")


# ---- CLI plumbing -----------------------------------------------------------------------------

def split_argv(argv) -> tuple[list[str], list[str]]:
    """Split at the first `--`: (arguments, command). ([...], []) when absent."""
    argv = list(argv)
    if "--" in argv:
        i = argv.index("--")
        return argv[:i], argv[i + 1:]
    return argv, []


def scrub(text: str) -> tuple[str, dict]:
    """Lazy import: scrub a string into (redacted, counts)."""
    import sstack_memory as M
    return M.scrub(text)


def refuse_secrets(values: list[str], label: str = "argv") -> None:
    """Refuse secret-shaped text without ever echoing the value."""
    for i, value in enumerate(values):
        _redacted, counts = scrub(value)
        if counts:
            raise SetupError(
                f"secret-shaped text in {label} #{i + 1}; pass secrets through the environment")


class _Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)

    def error(self, message):
        self.print_usage(sys.stderr)
        raise SetupError(message)


def _timeout_value(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("timeout must be a finite number > 0") from exc
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("timeout must be a finite number > 0")
    return value


def _build_parser() -> _Parser:
    parser = _Parser(prog="sstack-check", allow_abbrev=False)
    sub = parser.add_subparsers(dest="subcommand", required=True)

    rg = sub.add_parser("redgreen", allow_abbrev=False)
    rg.add_argument("mode", choices=("red", "green"))
    rg.add_argument("--run", required=True)
    rg.add_argument("--timeout", type=_timeout_value, default=300.0)
    rg.add_argument("--json", action="store_true")

    ev = sub.add_parser("evidence", allow_abbrev=False)
    ev_sub = ev.add_subparsers(dest="evidence_cmd", required=True)

    ev_run = ev_sub.add_parser("run", allow_abbrev=False)
    ev_run.add_argument("--run", required=True)
    ev_run.add_argument("--timeout", type=_timeout_value, default=300.0)
    ev_run.add_argument("--partial", default=None)
    ev_run.add_argument("--json", action="store_true")

    ev_claim = ev_sub.add_parser("claim", allow_abbrev=False)
    ev_claim.add_argument("--run", required=True)
    ev_claim.add_argument("--id", required=True)
    ev_claim.add_argument("--text", required=True)
    ev_claim.add_argument("--status", choices=("verified", "partial", "not_verified"), required=True)
    ev_claim.add_argument("--cites", action="append", default=None)
    ev_claim.add_argument("--not-verified", default="")
    ev_claim.add_argument("--json", action="store_true")

    ev_verify = ev_sub.add_parser("verify", allow_abbrev=False)
    ev_verify.add_argument("--run", required=True)
    ev_verify.add_argument("--json", action="store_true")

    pr = sub.add_parser("prose", allow_abbrev=False)
    pr.add_argument("--before", required=True)
    pr.add_argument("--after", required=True)
    pr.add_argument("--json", action="store_true")

    ins = sub.add_parser("instructions", allow_abbrev=False)
    ins.add_argument("files", nargs="*")
    ins.add_argument("--json", action="store_true")
    return parser


def finish(check, ok, errors, warnings, as_json, summary="", **extra) -> int:
    """Print the verdict (text or JSON) and return the exit code."""
    code = 0 if ok else 1
    errors = list(errors)
    warnings = list(warnings)
    if as_json:
        payload = {
            "check": check,
            "ok": bool(ok),
            "exit": code,
            "errors": errors,
            "warnings": warnings,
            "summary": summary,
        }
        payload.update(extra)
        print(json.dumps(payload))
        return code
    status = "PASS" if ok else "FAIL"
    if not summary:
        summary = "ok" if ok else (errors[0] if errors else "failed")
    print(f"{status} {check}: {summary}")
    for line in errors:
        print(line)
    for line in warnings:
        print(line if line.startswith("WARN") else f"WARN {line}")
    return code


# ---- command runner ---------------------------------------------------------------------------

def execute(argv: list[str], cwd: Path, timeout: float) -> dict:
    """Run argv without a shell, in its own process group; return exit/timed_out/secs/output."""
    started = time.monotonic()
    with tempfile.TemporaryFile() as out:
        try:
            proc = subprocess.Popen(
                A.resolve(list(argv)),
                cwd=str(cwd),
                stdout=out,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                **A.NEW_GROUP,
            )
        except OSError as exc:
            raise SetupError(f"could not start command: {exc}") from exc
        timed_out = False
        try:
            exit_code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                A.kill_group(proc)
            except BaseException:
                pass
            exit_code = None
        except BaseException:
            A.kill_group(proc)
            raise
        secs = time.monotonic() - started
        out.seek(0)
        raw = out.read()
        text = raw.decode("utf-8", "replace")
        redacted, _counts = scrub(text)
        tail = redacted.splitlines()[-40:]
        if tail:
            print("\n".join(tail), file=sys.stderr)
            sys.stderr.flush()
        return {"exit": exit_code, "timed_out": timed_out, "secs": secs, "output": redacted}


def _timestamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _git_root_or_error(cwd: Path) -> Path:
    root = git_root(cwd)
    if root is None:
        raise SetupError("not a git repo")
    return root.resolve()


# ---- redgreen ---------------------------------------------------------------------------------

ZERO = re.compile(
    r"(?im)^\s*Ran 0 tests\b|\bNO TESTS RAN\b|\bcollected 0 items\b|\brunning 0 tests\b"
    r"|\[no test files\]|\bno tests to run\b|\bNo tests? (?:files? )?found\b|^\s*0 passing\b")
SOME = re.compile(
    r"(?im)\bRan [1-9]\d* tests?\b|\bcollected [1-9]\d* items?\b|\brunning [1-9]\d* tests?\b"
    r"|\b[1-9]\d* (?:passed|failed|passing|failing|errors?)\b|^--- FAIL: "
    r"|^ok\s+\S+\s+(?:[\d.]+s|\(cached\))(?!.*no tests to run)")
BAD = re.compile(
    r"(?m)^(?:\s*|E\s+|(?:ERROR|FAILED)\b.* - )(?:[\w.]+\.)?"
    r"(SyntaxError|IndentationError|ImportError|ModuleNotFoundError|NameError)(?::|\s*$)")


def classify(output: str) -> dict:
    """Classify runner output into zero-test and wrong-reason signals."""
    match = BAD.search(output)
    return {
        "zero": bool(ZERO.search(output) and not SOME.search(output)),
        "wrong": match.group(1) if match else None,
    }


def _check_redgreen_run_dir(run_dir: Path) -> None:
    if not run_dir.is_dir():
        raise SetupError(f"run dir is not a directory: {run_dir}")


def _redgreen_record(root: Path, cwd: Path, argv: list[str], exit_code: int) -> dict:
    return {
        "v": 1,
        "ts": _timestamp(),
        "argv": list(argv),
        "cwd": D.rel(root, cwd),
        "exit": exit_code,
    }


def _cmd_redgreen(args, command: list[str]) -> int:
    run_dir = Path(args.run)
    _check_redgreen_run_dir(run_dir)
    if not command:
        raise SetupError("a command is required after --")
    log = run_dir / "redgreen.jsonl"
    if os.path.lexists(log) and log.is_symlink():
        raise SetupError(f"refusing symlinked redgreen log: {log}")
    refuse_secrets(command)
    cwd = Path.cwd()
    root = _git_root_or_error(cwd)

    if args.mode == "red":
        if os.path.lexists(log):
            load_jsonl(log, kind="redgreen")
        res = execute(command, cwd, args.timeout)
        errors = []
        if res["timed_out"]:
            errors.append(f"timed out after {args.timeout:g}s")
        elif res["exit"] == 0:
            errors.append("the test passed before the change")
        else:
            info = classify(res["output"])
            if info["zero"]:
                errors.append("ran zero tests")
            elif info["wrong"]:
                errors.append(f"failed with {info['wrong']}, not the missing behaviour")
        if errors:
            return finish("redgreen", False, errors, [], args.json, summary=errors[0])
        D._append_line(log, _redgreen_record(root, cwd, command, res["exit"]))
        return finish("redgreen", True, [], [], args.json, summary="red recorded")

    records = load_jsonl(log, kind="redgreen") if os.path.lexists(log) else []
    rel_cwd = D.rel(root, cwd)
    matched = any(
        isinstance(rec, dict)
        and rec.get("v") == 1
        and rec.get("argv") == command
        and rec.get("cwd") == rel_cwd
        and isinstance(rec.get("exit"), int)
        and not isinstance(rec.get("exit"), bool)
        and rec.get("exit") != 0
        for rec in records
    )
    if not matched:
        msg = "no red run for this exact command"
        return finish("redgreen", False, [msg], [], args.json, summary=msg)

    res = execute(command, cwd, args.timeout)
    errors = []
    if res["timed_out"]:
        errors.append(f"timed out after {args.timeout:g}s")
    elif res["exit"] != 0:
        errors.append(f"command exited {res['exit']}")
    elif classify(res["output"])["zero"]:
        errors.append("ran zero tests")
    if errors:
        return finish("redgreen", False, errors, [], args.json, summary=errors[0])
    return finish("redgreen", True, [], [], args.json, summary="green passed")


# ---- evidence ---------------------------------------------------------------------------------

def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_finite_number(value) -> bool:
    if not _is_number(value):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _git_bytes(root: Path, *args: str) -> bytes | None:
    """Run git in binary mode so NUL-delimited paths keep literal carriage returns."""
    try:
        r = subprocess.run(A.resolve(["git", "-C", str(root), *args]),
                           capture_output=True, stdin=subprocess.DEVNULL)
    except OSError:
        return None
    return r.stdout if r.returncode == 0 else None


def _status_entries(status: bytes) -> list[tuple[str, str]]:
    """Parse `git status --porcelain=v1 -z` bytes into lossless (path, XY) rows."""
    entries = []
    fields = iter(status.split(b"\0"))
    for entry in fields:
        if not entry:
            continue
        code = entry[:2].decode("ascii", "replace")
        if any(ch in "RC" for ch in code):
            next(fields, None)
        entries.append((os.fsdecode(entry[3:]), code))
    return entries


def _excluded_run_path(rel: str) -> bool:
    if rel == ".sstack/runs" or rel.startswith(".sstack/runs/"):
        return True
    if os.name == "nt":
        return rel == ".sstack\\runs" or rel.startswith(".sstack\\runs\\")
    return False


def _hash_tree(root: Path) -> str:
    """Fallback for a nested directory: hash every non-.git file below it."""
    rows = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(name for name in dirnames if name != ".git")
        for name in sorted(filenames):
            if name == ".git":
                continue
            path = Path(dirpath) / name
            rel = path.relative_to(root).as_posix()
            try:
                if path.is_symlink():
                    rows.append([rel, "link:" + os.readlink(path), None])
                    continue
                st = os.stat(path)
                executable = os.name != "nt" and bool(st.st_mode & 0o111)
                kind = "x" if executable else "f"
                rows.append([rel, kind, D._sha(path.read_bytes())])
            except OSError:
                rows.append([rel, "-", None])
    rows.sort(key=lambda row: row[0])
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode("utf-8")).hexdigest()


MAX_FINGERPRINT_DEPTH = 5


def fingerprint(root: Path, _depth: int = 0) -> str:
    """SHA-256 over HEAD, staged index entries, and working-tree rows (excluding .sstack/runs)."""
    root = Path(root)
    status = _git_bytes(root, "status", "--porcelain=v1", "-z",
                        "--untracked-files=all", "--no-renames")
    if status is None:
        if _depth > 0:
            return _hash_tree(root)
        raise SetupError("not a git repo or git status failed")
    head_raw = D._git(root, "rev-parse", "HEAD")
    head = (head_raw or "").strip() or "unborn"
    index_raw = _git_bytes(root, "ls-files", "-s", "-z")
    index_sha = D._sha(index_raw) if index_raw is not None else None
    rows = []
    for rel, code in _status_entries(status):
        if _excluded_run_path(rel):
            continue
        path = root / rel
        try:
            is_link = path.is_symlink()
        except OSError:
            is_link = False
        if is_link:
            try:
                target = os.readlink(path)
            except OSError:
                target = ""
            kind, digest = "link:" + target, None
        elif path.is_dir():
            if _depth < MAX_FINGERPRINT_DEPTH:
                try:
                    digest = fingerprint(path, _depth=_depth + 1)
                except SetupError:
                    digest = _hash_tree(path)
            else:
                digest = _hash_tree(path)
            kind = "dir"
        else:
            try:
                st = os.stat(path)
            except OSError:
                kind, digest = "-", None
            else:
                if stat.S_ISREG(st.st_mode):
                    executable = os.name != "nt" and bool(st.st_mode & 0o111)
                    kind = "x" if executable else "f"
                    try:
                        digest = D._sha(path.read_bytes())
                    except OSError:
                        digest = None
                else:
                    kind, digest = "-", None
        rows.append([rel, code, kind, digest])
    rows.sort(key=lambda row: row[0])
    payload = json.dumps([head, index_sha, rows], sort_keys=True).encode("utf-8", "surrogateescape")
    return hashlib.sha256(payload).hexdigest()


def _validate_run_dir(root: Path, run_dir: Path) -> Path:
    if not run_dir.is_dir():
        raise SetupError(f"run dir is not a directory: {run_dir}")
    root_r = Path(root).resolve()
    run_r = run_dir.resolve()
    if run_r.is_relative_to(root_r):
        runs_root = (root_r / ".sstack" / "runs").resolve()
        if not (run_r == runs_root or run_r.is_relative_to(runs_root)):
            raise SetupError("run dir must be under .sstack/runs/ or outside the repo")
    return run_r


def _evidence_path(run_dir: Path) -> Path:
    path = run_dir / "evidence.jsonl"
    if os.path.lexists(path) and path.is_symlink():
        raise SetupError(f"refusing symlinked evidence log: {path}")
    return path


def _corrupt(line_no: int, why: str, file_name: str):
    return CorruptLog(line_no, why, file_name)


def _validate_evidence_record(obj: dict, line_no: int, file_name: str, seen_run_ids: set) -> None:
    def bad(why):
        raise _corrupt(line_no, why, file_name)

    v = obj.get("v")
    if not _is_int(v) or v != 1:
        bad("unsupported or missing v")
    kind = obj.get("type")
    if kind not in ("run", "claim"):
        bad("unknown type")
    if kind == "run":
        for key in ("id", "ts", "cwd", "why", "tree", "tree_after"):
            if not isinstance(obj.get(key), str):
                bad(f"run field {key} missing or not a string")
        argv = obj.get("argv")
        if not isinstance(argv, list) or not all(isinstance(item, str) for item in argv):
            bad("run field argv must be a list of strings")
        exit_code = obj.get("exit")
        if not (exit_code is None or _is_int(exit_code)):
            bad("run field exit must be an integer or null")
        if not isinstance(obj.get("timed_out"), bool):
            bad("run field timed_out must be a boolean")
        if not _is_finite_number(obj.get("secs")):
            bad("run field secs must be a finite number")
        if obj.get("scope") not in ("full", "partial"):
            bad("run field scope must be full or partial")
        run_id = obj["id"]
        if run_id in seen_run_ids:
            bad(f"duplicate run id {run_id}")
        seen_run_ids.add(run_id)
    else:
        for key in ("id", "ts", "text", "not_verified"):
            if not isinstance(obj.get(key), str):
                bad(f"claim field {key} missing or not a string")
        if obj.get("status") not in ("verified", "partial", "not_verified"):
            bad("claim field status is invalid")
        cites = obj.get("cites")
        if not isinstance(cites, list) or not all(isinstance(item, str) for item in cites):
            bad("claim field cites must be a list of strings")


def _reject_constant(value: str):
    raise ValueError(f"non-standard JSON constant: {value}")


def load_jsonl(path: Path, *, kind: str = "evidence") -> list[dict]:
    """Read a locked JSONL log, failing closed with the line number on any bad line."""
    path = Path(path)
    file_name = path.name
    with open(path, "rb") as handle:
        D._flock(handle)
        handle.seek(0)
        data = handle.read()
    if not data:
        return []
    if not data.endswith(b"\n"):
        line_no = data.count(b"\n") + 1
        raise CorruptLog(line_no, "truncated last line (no trailing newline)", file_name)
    raw_lines = data.split(b"\n")
    if raw_lines and raw_lines[-1] == b"":
        raw_lines.pop()
    records = []
    seen_run_ids = set()
    for line_no, raw_line in enumerate(raw_lines, 1):
        if raw_line.strip() == b"":
            raise CorruptLog(line_no, "blank line", file_name)
        try:
            text = raw_line.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CorruptLog(line_no, "invalid UTF-8", file_name) from exc
        try:
            obj = json.loads(text, parse_constant=_reject_constant)
        except (ValueError, RecursionError) as exc:
            raise CorruptLog(line_no, "invalid JSON", file_name) from exc
        if not isinstance(obj, dict):
            raise CorruptLog(line_no, "not a JSON object", file_name)
        try:
            json.dumps(obj, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError as exc:
            raise CorruptLog(line_no, "invalid Unicode surrogate", file_name) from exc
        if kind == "evidence":
            _validate_evidence_record(obj, line_no, file_name, seen_run_ids)
        records.append(obj)
    return records


def claim_problems(claim: dict, runs: dict[str, dict], current_tree: str) -> list[str]:
    """Problems with one claim against runs keyed by id and the current tree."""
    cid = claim.get("id", "")
    status = claim.get("status")
    problems = []
    if status in ("partial", "not_verified"):
        if not str(claim.get("not_verified", "")).strip():
            problems.append(
                f"claim {cid}: status {status} needs non-empty --not-verified text")
        return problems
    if status != "verified":
        return [f"claim {cid}: unsupported status {status!r}"]
    cites = claim.get("cites") or []
    if not cites:
        problems.append(f"claim {cid}: status verified needs at least one --cites <run-id>")
        return problems
    for cite in cites:
        run = runs.get(cite)
        if run is None:
            problems.append(f"claim {cid}: cited run {cite} not found")
            continue
        if run.get("timed_out"):
            problems.append(f"claim {cid}: cited run {cite} timed out")
            continue
        if run.get("exit") != 0:
            problems.append(f"claim {cid}: cited run {cite} failed (exit {run.get('exit')})")
            continue
        if run.get("scope") != "full":
            problems.append(f"claim {cid}: cited run {cite} is partial")
            continue
        if run.get("tree") != run.get("tree_after"):
            problems.append(
                f"claim {cid}: cited run {cite}: the command changed the tree; run it again")
            continue
        if run.get("tree") != current_tree:
            problems.append(
                f"claim {cid}: cited run {cite}: stale: the repo changed since; "
                "re-run it, then claim again")
    return problems


def evidence_errors(root: Path, run_dir: Path) -> tuple[list[str], str]:
    """Validate the latest claim per id; returns (errors, '<n> claim(s), <m> run(s)')."""
    root = Path(root)
    run_r = _validate_run_dir(root, Path(run_dir))
    log = _evidence_path(run_r)
    if not os.path.lexists(log):
        raise SetupError(f"no evidence.jsonl in {run_r}")
    records = load_jsonl(log)
    runs = {}
    latest = {}
    for rec in records:
        if rec.get("type") == "run":
            runs[rec["id"]] = rec
        elif rec.get("type") == "claim":
            latest[rec["id"]] = rec
    current_tree = fingerprint(root)
    errors = []
    for claim in latest.values():
        errors.extend(claim_problems(claim, runs, current_tree))
    return errors, f"{len(latest)} claim(s), {len(runs)} run(s)"


def _run_evidence(args, command: list[str]) -> int:
    if not command:
        raise SetupError("a command is required after --")
    refuse_secrets(command)
    if args.partial is not None:
        refuse_secrets([args.partial], "--partial")
        if not args.partial.strip():
            raise SetupError("--partial requires a non-empty reason")
    cwd = Path.cwd()
    root = _git_root_or_error(cwd)
    run_r = _validate_run_dir(root, Path(args.run))
    log = _evidence_path(run_r)
    if os.path.lexists(log):
        load_jsonl(log)

    tree_before = fingerprint(root)
    res = execute(command, cwd, args.timeout)
    tree_after = fingerprint(root)
    run_id = f"r-{secrets.token_hex(4)}"
    partial = args.partial
    record = {
        "v": 1,
        "type": "run",
        "id": run_id,
        "ts": _timestamp(),
        "argv": list(command),
        "cwd": D.rel(root, cwd),
        "exit": res["exit"],
        "timed_out": res["timed_out"],
        "secs": round(res["secs"], 3),
        "scope": "partial" if partial is not None else "full",
        "why": partial if partial is not None else "",
        "tree": tree_before,
        "tree_after": tree_after,
    }
    D._append_line(log, record)
    ok = res["exit"] == 0 and not res["timed_out"]
    errors = []
    if res["timed_out"]:
        errors.append(f"timed out after {args.timeout:g}s")
    elif res["exit"] != 0:
        errors.append(f"command exited {res['exit']}")
    return finish("evidence", ok, errors, [], args.json, summary=f"run {run_id}", run_id=run_id)


def _claim_evidence(args, command: list[str]) -> int:
    if command:
        raise SetupError("evidence claim takes no command after --")
    refuse_secrets([args.id], "--id")
    refuse_secrets([args.text], "--text")
    if args.not_verified:
        refuse_secrets([args.not_verified], "--not-verified")
    if args.cites:
        refuse_secrets(list(args.cites), "--cites")
    cwd = Path.cwd()
    root = _git_root_or_error(cwd)
    run_r = _validate_run_dir(root, Path(args.run))
    log = _evidence_path(run_r)
    records = load_jsonl(log) if os.path.lexists(log) else []
    runs = {rec["id"]: rec for rec in records if rec.get("type") == "run"}
    claim = {
        "v": 1,
        "type": "claim",
        "id": args.id,
        "ts": _timestamp(),
        "text": args.text,
        "status": args.status,
        "cites": list(args.cites or []),
        "not_verified": args.not_verified or "",
    }
    problems = claim_problems(claim, runs, fingerprint(root))
    if problems:
        return finish("evidence", False, problems, [], args.json,
                      summary=f"claim {args.id} refused")
    D._append_line(log, claim)
    return finish("evidence", True, [], [], args.json,
                  summary=f"claim {args.id} {args.status}", claim_id=args.id)


def _verify_evidence(args, command: list[str]) -> int:
    if command:
        raise SetupError("evidence verify takes no command after --")
    cwd = Path.cwd()
    root = _git_root_or_error(cwd)
    run_r = _validate_run_dir(root, Path(args.run))
    errors, label = evidence_errors(root, run_r)
    return finish("evidence", not errors, errors, [], args.json, summary=label, label=label)


def _cmd_evidence(args, command: list[str]) -> int:
    if args.evidence_cmd == "run":
        return _run_evidence(args, command)
    if args.evidence_cmd == "claim":
        return _claim_evidence(args, command)
    if args.evidence_cmd == "verify":
        return _verify_evidence(args, command)
    raise SetupError("unknown evidence subcommand")


# ---- prose ------------------------------------------------------------------------------------

FENCE = re.compile(r"(?ms)^[ \t]*(```+|~~~+)[^\n]*\n.*?^[ \t]*\1[ \t]*$\n?")
URL = re.compile(r"https?://[^\s<>()\[\]\"'`]+")
MDLINK = re.compile(r"\]\(([^)\s]+)[^)]*\)")
CODE = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")
FILE = re.compile(
    r"(?<![\w.])/?(?:[\w.@~-]+/)*[\w.-]*\w\."
    r"(?:py|pyi|js|jsx|ts|tsx|mjs|md|toml|jsonl|json|ya?ml|sh|cmd|txt|html|css|go|rs|java|rb"
    r"|c|h|cpp|sql|lock|cfg|ini|env|xml|csv|png|svg|mmd|log)\b(?!\w)")
UNIT = (r"%|ns|µs|us|ms|s|sec|secs|seconds?|m|min|mins|minutes?|h|hours?|d|days?|weeks?"
        r"|months?|years?|B|KB|MB|GB|TB|KiB|MiB|GiB|bytes?|px|rem|em|Hz|kHz|MHz|GHz|rps|qps"
        r"|x|lines?|tokens?|requests?|users?")
NUM = re.compile(
    rf"(?<![\w.])([$€£]?v?[-+]?\d[\d,]*(?:[.\-:/]\d+)*)(?:\s?({UNIT})(?![\w/]))?")
ORD = re.compile(r"(?m)^\s*\d+[.)]\s+")
CAV = {
    "negation": (
        r"\b(?:not|never|un)[ -]?(?:yet )?(?:been )?(?:tested|verified|run|covered|supported"
        r"|checked)\b|\b(?:could|did|can|does|do)(?: not|n't|not) \w+"),
    "condition": r"\b(?:only|except|unless)\b",
    "risk": r"\b(?:caveats?|warnings?|known issues?|limitations?|risks?)\b",
}
_CAV_RX = {name: re.compile(pattern, re.I) for name, pattern in CAV.items()}

FILLER_PHRASES = (
    "I hope this helps",
    "Great question",
    "Certainly!",
    "it is important to note",
    "in order to",
    "due to the fact that",
    "as an AI",
    "feel free to",
    "needless to say",
)
_FILLER_RX = [
    (phrase, re.compile(
        r"(?<!\w)" + re.escape(phrase).replace(r"\ ", r"\s+") + r"(?!\w)", re.I))
    for phrase in FILLER_PHRASES
]


def _normalize_prose(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\u2019", "'").replace("\r\n", "\n")
    return text


def _number_tokens(text: str) -> list[str]:
    out = []
    for match in NUM.finditer(text):
        number = match.group(1).replace(",", "")
        unit = match.group(2)
        out.append(f"{number} {unit}" if unit else number)
    return out


def invariants(text: str) -> dict:
    """Extract the lossless invariants of prose, in extraction order."""
    text = _normalize_prose(text)
    work = FENCE.sub(" ", text)
    links = []
    for rx in (URL, MDLINK):
        for match in rx.finditer(work):
            value = match.group(1) if rx is MDLINK else match.group(0)
            if value not in links:
                links.append(value)
        work = rx.sub(" ", work)
    codes = []
    for match in CODE.finditer(work):
        value = match.group(1)
        if value not in codes:
            codes.append(value)
    work = CODE.sub(" ", work)
    files = []
    for match in FILE.finditer(work):
        value = match.group(0)
        if value not in files:
            files.append(value)
    work = FILE.sub(" ", work)
    work = ORD.sub("", work)
    numbers = []
    for value in _number_tokens(work):
        if value not in numbers:
            numbers.append(value)
    work = NUM.sub(" ", work)
    caveat_counts = {}
    caveat_matches = {}
    for name, rx in _CAV_RX.items():
        matches = rx.findall(work)
        caveat_counts[name] = len(matches)
        unique = []
        for item in matches:
            if item not in unique:
                unique.append(item)
        caveat_matches[name] = unique
    return {
        "link": links,
        "code": codes,
        "file": files,
        "number": numbers,
        "caveat": caveat_counts,
        "caveat_matches": caveat_matches,
    }


def _has_whole_token(kind: str, value: str, text: str) -> bool:
    if kind == "number":
        pattern = r"(?<![\w.,+/-])" + re.escape(value) + r"(?![\w./])"
    elif kind == "file":
        pattern = r"(?<![\w./-])" + re.escape(value) + r"(?![\w/-]|\.\w)"
    else:
        pattern = r"(?<![\w/])" + re.escape(value) + r"(?![\w/]|\.\w)"
    return re.search(pattern, text) is not None


def dropped(before: str, after: str) -> list[tuple[str, str]]:
    """List (kind, value) invariants present in before and missing from after."""
    before_inv = invariants(before)
    after_inv = invariants(after)
    after_norm = _normalize_prose(after)
    after_sets = {
        kind: set(after_inv[kind]) for kind in ("link", "code", "file", "number")
    }
    after_raw_numbers = set(_number_tokens(after_norm))
    out = []
    for kind in ("link", "code", "file", "number"):
        for item in before_inv[kind]:
            if item in after_sets[kind]:
                continue
            if kind == "number" and item in after_raw_numbers:
                continue
            if _has_whole_token(kind, item, after_norm):
                continue
            out.append((kind, item))
    for name in ("negation", "condition", "risk"):
        before_count = before_inv["caveat"][name]
        after_count = after_inv["caveat"][name]
        if after_count < before_count:
            detail = f"{before_count} -> {after_count}"
            examples = before_inv["caveat_matches"][name]
            if examples:
                detail += ": " + "; ".join(examples)
            out.append((f"caveat ({name})", detail))
    return out


def filler(text: str) -> list[str]:
    """Return WARN lines for chatbot filler in after, outside fenced code blocks."""
    text = _normalize_prose(text)
    clean = FENCE.sub(lambda match: "\n" * match.group(0).count("\n"), text)
    out = []
    for line_no, line in enumerate(clean.split("\n"), 1):
        for phrase, rx in _FILLER_RX:
            if rx.search(line):
                out.append(f"WARN line {line_no}: {phrase}")
    return out


def _cmd_prose(args, command: list[str]) -> int:
    if command:
        raise SetupError("prose takes no command after --")
    before = Path(args.before).read_text(encoding="utf-8")
    after = Path(args.after).read_text(encoding="utf-8")
    drops = dropped(before, after)
    errors = [f"dropped {kind}: {value}" for kind, value in drops]
    warnings = filler(after)
    summary = "no drops" if not errors else f"{len(errors)} drop(s)"
    return finish("prose", not errors, errors, warnings, args.json, summary=summary)


# ---- instructions -----------------------------------------------------------------------------

_MD_HEAD = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_PIT_HEAD = re.compile(r"(?i)\b(?:pitfalls?|gotchas?|lessons?|gets? wrong)\b")
_DATE = re.compile(r"\b\d{4}-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01]))?\b")
_FENCE_LINE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")
_TOOLS = frozenset(
    "python python3 pip uv pytest npm pnpm yarn bun npx node make cargo go just docker git gh "
    "mvn gradle bundle rake dotnet swift".split())


def _display_path(base: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _scan_blocks(lines: list[str]):
    infos = [None] * len(lines)
    blocks = []
    current = None
    for idx, line in enumerate(lines):
        match = _FENCE_LINE.match(line)
        if current is None:
            if match:
                marker = match.group(1)
                info = match.group(2).strip()
                lang = info.split()[0].lower() if info else ""
                current = {
                    "char": marker[0],
                    "len": len(marker),
                    "lang": lang,
                    "open": idx,
                    "content": [],
                    "line_nos": [],
                }
                infos[idx] = ("open", lang)
            else:
                infos[idx] = None
        else:
            if (match and match.group(1)[0] == current["char"]
                    and len(match.group(1)) >= current["len"]
                    and not match.group(2).strip()):
                current["close"] = idx
                infos[idx] = ("close", current["lang"])
                blocks.append(current)
                current = None
            else:
                current["content"].append(line)
                current["line_nos"].append(idx)
                infos[idx] = ("content", current["lang"])
    if current is not None:
        blocks.append(current)
    return infos, blocks


def _is_command_span(span: str) -> bool:
    text = span.strip()
    words = text.split()
    if not words:
        return False
    first = words[0]
    if first.startswith(("./", "bin/", "scripts/")):
        return True
    if len(words) < 2:
        return False
    return first in _TOOLS


def _skip_path_line(line: str) -> bool:
    low = line.replace("\u2019", "'").lower()
    return ("never" in low or "don't" in low or "do not" in low
            or "sstack-check: ignore" in low)


def _clean_path_token(token: str) -> str | None:
    text = token.strip()
    if "://" in text:
        return None
    if re.match(r"(?i)^(?:mailto|tel|data):", text):
        return None
    if re.match(r"^[\w.-]+@[\w.-]+:", text):
        return None
    before = text
    text = text.split("#", 1)[0]
    text = re.sub(r":\d+(?::\d+)?$", "", text)
    if any(ch in before for ch in "<>*{}|=…"):
        return None
    text = text.strip("`\"'").lstrip("(\"'")
    text = text.rstrip(".,;:!?)]}\"'")
    if not text:
        return None
    if any(ch in text for ch in "<>*{}|=…"):
        return None
    if text[0] in "/~$@-#":
        return None
    base_name = text.rstrip("/").rsplit("/", 1)[-1]
    if base_name.startswith(".env"):
        return None
    return text


def _has_extension(token: str) -> bool:
    name = token.rstrip("/").rsplit("/", 1)[-1]
    return "." in name and name not in (".", "..")


def _first_segment(token: str) -> str:
    text = token
    while text.startswith("./"):
        text = text[2:]
    return text.split("/", 1)[0]


def _git_ignored(base: Path, token: str, in_git: bool) -> bool:
    if not in_git:
        return False
    path = token[2:] if token.startswith("./") else token
    try:
        result = subprocess.run(
            ["git", "-C", str(base), "check-ignore", "-q", "--", path],
            capture_output=True,
        )
    except OSError:
        return False
    return result.returncode == 0


def _lint_instruction_file(base: Path, path: Path, display: str, raw: bytes,
                           text: str, in_git: bool) -> list[str]:
    lines = text.splitlines()
    n_lines = len(lines)
    problems = []
    seen = set()

    def add(line_no: int, message: str) -> None:
        problem = f"{display}:{line_no}: {message}"
        if problem not in seen:
            seen.add(problem)
            problems.append(problem)

    if n_lines > 200:
        add(201, f"exceeds 200 lines ({n_lines})")
    if len(raw) > 12288:
        add(1, f"exceeds 12288 bytes ({len(raw)})")

    infos, blocks = _scan_blocks(lines)

    if n_lines > 40:
        half = n_lines // 2
        found = False
        for block in blocks:
            if block["lang"] not in ("sh", "bash", "shell"):
                continue
            first_content = next(
                (line_no for part, line_no in zip(block["content"], block["line_nos"])
                 if part.strip()),
                None)
            if first_content is not None and first_content + 1 <= half:
                found = True
                break
        if not found:
            for idx in range(min(half, n_lines)):
                if infos[idx] is not None:
                    continue
                for match in CODE.finditer(lines[idx]):
                    if _is_command_span(match.group(1)):
                        found = True
                        break
                if found:
                    break
        if not found:
            add(1, f"no command in the top half (first {half} lines)")

    for idx, line in enumerate(lines):
        lineno = idx + 1
        info = infos[idx]
        candidates: list[tuple[str, bool]] = []
        if info is None:
            for match in MDLINK.finditer(line):
                candidates.append((match.group(1), True))
            for match in CODE.finditer(line):
                span = match.group(1)
                if "/" in span:
                    for token in span.split():
                        if "/" in token:
                            candidates.append((token, False))
        elif info[0] == "content" and info[1] in ("sh", "bash", "shell"):
            for token in line.split():
                if "/" in token:
                    candidates.append((token, False))
        if not candidates or _skip_path_line(line):
            continue
        for candidate, is_mdlink in candidates:
            token = _clean_path_token(candidate)
            if token is None:
                continue
            if is_mdlink:
                token = urllib.parse.unquote(token)
            if "/" in token:
                first = _first_segment(token)
                if first and "." in first and not (base / first).is_dir():
                    continue
            if not _has_extension(token):
                first = _first_segment(token)
                if not (first and (base / first).is_dir()):
                    continue
            if _git_ignored(base, token, in_git):
                continue
            if ((path.parent / token).exists() or (base / token).exists()):
                continue
            add(lineno, f"path not found: {token}")

    pit_level = None
    for idx, line in enumerate(lines):
        info = infos[idx]
        if info is not None:
            continue
        heading = _MD_HEAD.match(line)
        if heading:
            level = len(heading.group(1))
            if _PIT_HEAD.search(heading.group(2)):
                pit_level = level
            elif pit_level is not None and level <= pit_level:
                pit_level = None
            continue
        if pit_level is not None and re.match(r"^[-*] ", line):
            if not _DATE.search(line):
                add(idx + 1, "pitfall bullet has no date (YYYY-MM or YYYY-MM-DD)")
    return problems


def lint_instructions(root: Path | None, files: list[Path] | None = None) -> tuple[list[str], list[str]]:
    """Lint AGENTS.md/CLAUDE.md (or explicit files); returns (checked, problems)."""
    base = Path(root) if root is not None else Path.cwd()
    chosen = []
    seen_paths = set()
    if files:
        for item in files:
            path = Path(item)
            if not path.exists():
                raise SetupError(f"instruction file not found: {item}")
            if not path.is_file():
                raise SetupError(f"instruction file is not a file: {item}")
            key = path.resolve()
            if key not in seen_paths:
                seen_paths.add(key)
                chosen.append(path)
    else:
        for name in ("AGENTS.md", "CLAUDE.md"):
            path = base / name
            if path.exists():
                key = path.resolve()
                if key not in seen_paths:
                    seen_paths.add(key)
                    chosen.append(path)
    in_git = git_root(base) is not None
    checked = []
    problems = []
    for path in chosen:
        display = _display_path(base, path)
        checked.append(display)
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SetupError(f"{display}: not valid UTF-8: {exc}") from exc
        problems.extend(_lint_instruction_file(base, path, display, raw, text, in_git))
    return checked, problems


def _cmd_instructions(args, command: list[str]) -> int:
    if command:
        raise SetupError("instructions takes no command after --")
    cwd = Path.cwd()
    root = git_root(cwd) or cwd
    files = [Path(item) for item in args.files] if args.files else None
    checked, problems = lint_instructions(root, files)
    if not checked:
        summary = "no instruction files"
    else:
        summary = f"{len(checked)} file(s) checked"
    return finish("instructions", not problems, problems, [], args.json,
                  summary=summary, checked=checked)


# ---- entry point ------------------------------------------------------------------------------

def main(argv=None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    head, command = split_argv(raw)
    parser = _build_parser()
    try:
        args = parser.parse_args(head)
    except SetupError as exc:
        print(f"sstack-check: {exc}", file=sys.stderr)
        return 2
    check = args.subcommand
    as_json = bool(getattr(args, "json", False))
    try:
        if check == "redgreen":
            return _cmd_redgreen(args, command)
        if check == "evidence":
            return _cmd_evidence(args, command)
        if check == "prose":
            return _cmd_prose(args, command)
        if check == "instructions":
            return _cmd_instructions(args, command)
        raise SetupError(f"unknown subcommand: {check}")
    except CorruptLog as exc:
        return finish(check, False, [str(exc)], [], as_json, summary=str(exc))
    except (SetupError, OSError, UnicodeDecodeError) as exc:
        print(f"sstack-check: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
