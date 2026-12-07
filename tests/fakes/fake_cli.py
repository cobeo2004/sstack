#!/usr/bin/env python3
"""Stand-in for external CLIs, symlinked by name: t3 claude codex pi cursor-agent orca conductor.
Every call appends `<name> <args>` to $FAKE_CALLS_LOG (default: calls.log beside the link).
Harness CLIs and t3 print `REPORT <name>`. orca/conductor: the create call writes `REPORT <name>`
to the report path named in the prompt (the child "finishes" at once); FAKE_ORCA_STATE sets
`worker-show`'s worker state (default succeeded; "running" = not settled), FAKE_CONDUCTOR_STATUS
the workspace status (default idle)."""
import json, os, re, shlex, sys
from pathlib import Path

name, args = Path(sys.argv[0]).name, sys.argv[1:]
log = os.environ.get("FAKE_CALLS_LOG") or str(Path(sys.argv[0]).absolute().parent / "calls.log")
with open(log, "a") as f:
    f.write(shlex.join([name, *args]) + "\n")


def child_report(prompt: str) -> None:
    m = re.search(r"Write your report to (.+?)\.(?:\s|$)", prompt)
    if m:
        Path(m.group(1)).write_text(f"REPORT {name}\n")


def opt(flag: str) -> str:
    return args[args.index(flag) + 1]


def next_id(prefix):
    counter = Path(log + "." + prefix + ".counter")
    value = int(counter.read_text() if counter.exists() else "0") + 1
    counter.write_text(str(value))
    return f"{prefix}-{value}"


if name == "t3" and args[:2] == ["thread", "start"] and "--json" in args:
    if ("--provider" in args) != ("--model" in args):
        print("--provider and --model go together", file=sys.stderr)
        sys.exit(1)
    sys.stdin.read()
    print(json.dumps({"threadId": next_id("thr")}))
    sys.exit(0)
if name == "t3" and args[:2] == ["thread", "send"]:
    sys.stdin.read()
    sys.exit(int(os.environ.get("FAKE_T3_SEND_EXIT", "0")))
if name == "t3" and os.environ.get("FAKE_T3_DIR") and args[:2] in (["thread", "list"], ["thread", "show"]):
    # backfill's T3 adapter: canned `thread list --json` / `thread show <id> --messages N --json`
    f = Path(os.environ["FAKE_T3_DIR"]) / ("list.json" if args[1] == "list" else f"show-{args[2]}.json")
    if not f.is_file():
        print(f"Thread {args[2]} is no longer available.", file=sys.stderr)
        sys.exit(1)
    print(f.read_text(encoding="utf-8"))
    sys.exit(0)
if name == "t3" and args[:2] == ["thread", "show"]:
    if args[2] in os.environ.get("FAKE_T3_GONE", "").split(","):
        print(f"Thread {args[2]} is no longer available.", file=sys.stderr)
        sys.exit(1)
    print(json.dumps({"threadId": args[2]}))
    sys.exit(0)
if name == "orca" and len(args) > 1:
    sub = args[1]
    gone = os.environ.get("FAKE_ORCA_GONE", "").split(",")
    if sub == "worker-start" and os.environ.get("FAKE_ORCA_IDS"):
        print(json.dumps({"ok": True, "result": {"dispatchId": next_id("ctx")}}))
        sys.exit(0)
    if sub in ("worker-show", "worker-stop") and any(arg in gone for arg in args[2:]):
        print("stop_unknown" if sub == "worker-stop" else "not found", file=sys.stderr)
        sys.exit(1)
    if sub == "send":
        sys.exit(1 if os.environ.get("FAKE_ORCA_SEND_FAIL") or os.environ.get("FAKE_ORCA_ORCH_OFF") else 0)
    if sub == "check" and os.environ.get("FAKE_ORCA_MAILBOX") and not os.environ.get("FAKE_ORCA_ORCH_OFF"):
        mailbox = Path(os.environ["FAKE_ORCA_MAILBOX"])
        print(mailbox.read_text())
        if "--peek" not in args:
            mailbox.write_text("")
        sys.exit(0)
    if sub in ("check", "worker-stop"):
        sys.exit(1 if os.environ.get("FAKE_ORCA_ORCH_OFF") else 0)
if name == "orca" and args == ["status", "--json"]:
    print(json.dumps({"ok": True}))
    sys.exit(0)


if name == "orca":
    sub = args[1] if len(args) > 1 else ""
    if sub == "worker-start":
        child_report(opt("--spec"))
        print(json.dumps({"ok": True, "result": {"dispatchId": "ctx-1", "taskId": "task-1", "state": "ready"}}))
    elif sub == "worker-show":
        state = os.environ.get("FAKE_ORCA_STATE", "succeeded")
        stage = "running" if state == "running" else "settled"
        print(json.dumps({"ok": True, "result": {"dispatchId": "ctx-1", "state": state, "stage": stage,
                                                 "liveness": "live"}}))
elif name == "conductor":
    sub = " ".join(args[:2])
    if sub == "workspace create":
        print(json.dumps({"id": "ws-1"}))
    elif sub == "message create":
        child_report(opt("--message"))
    elif sub == "workspace status":
        print(json.dumps({"status": os.environ.get("FAKE_CONDUCTOR_STATUS", "idle")}))
else:
    sys.stdin.read()
    print(f"REPORT {name}")
