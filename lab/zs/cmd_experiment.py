"""`zs experiment run|status`: submit an experiment to the lab GPU gateway.

Ported from orchestrator/zs (`experiment_files`, `valid_experiment_id`,
`cmd_experiment`) to the lab plugin interface. Talks to `gateway_url` from
/opt/zslab/config.json, token from ZEROSEARCH_TOKEN (both via zslib).

The lab gateway refuses a non-preflight run with status `loop_gate` when the
research loop has not been followed this cycle; this CLI only prints that.
"""

import json
import os
import re
import time
from pathlib import Path

from zslib import AGENT_ID, GATEWAY, PROBLEM, fail, request_json

EXPERIMENT_POLL_SECONDS = 10
RUNS_DIR = Path(os.environ.get("ZS_RUNS_DIR", "/runs"))
# Small experiment files sent with `zs experiment run`: the gateway stages them
# itself because a sandbox does not always see its own fresh /runs writes.
STAGED_SUFFIXES = (".py", ".json")
STAGED_MAX_BYTES = 2 * 1024 * 1024
STAGED_SKIP_DIRS = {"out", "__pycache__", ".git", "node_modules"}


def valid_experiment_id(exp_id: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_-]+", exp_id))


def _print_missing(body: dict) -> None:
    for item in body.get("missing") or []:
        if isinstance(item, dict):
            print(f"not sufficiently done: {item.get('step')} - {item.get('question')}")


def _zs_result(body: dict, call_id: str = "") -> None:
    """The last line the Pi extension parses: one compact JSON object."""
    payload = {
        "status": body.get("status"),
        "error": body.get("error"),
        "missing": body.get("missing") or [],
        "call_id": body.get("call_id") or call_id,
        "cost_usd": body.get("cost_usd"),
    }
    print("ZS_RESULT " + json.dumps(payload, separators=(",", ":")))


def experiment_files(exp_dir: Path) -> dict:
    """{relpath: text} for the experiment's small source files, or {} if too big."""
    files, total = {}, 0
    for path in sorted(exp_dir.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(exp_dir)
        if any(part in STAGED_SKIP_DIRS for part in rel.parts[:-1]):
            continue
        if path.suffix not in STAGED_SUFFIXES:
            continue
        try:
            data = path.read_bytes()
            text = data.decode()
        except (OSError, UnicodeDecodeError):
            return {}
        total += len(data)
        if total > STAGED_MAX_BYTES:
            return {}
        files[rel.as_posix()] = text
    return files


def cmd_experiment(args) -> int:
    if not GATEWAY:
        return fail("gateway_url not set in /opt/zslab/config.json")
    if args.exp_cmd == "status":
        status, body = request_json(f"{GATEWAY}/run/{args.call_id}")
        _print_missing(body)
        print(json.dumps(body, indent=2))
        _zs_result(body, args.call_id)
        return 0 if status in (200, 202) else 1
    if not AGENT_ID:
        return fail("agent_id not set in /opt/zslab/config.json")
    if not valid_experiment_id(args.exp_id):
        return fail("experiment id must match [A-Za-z0-9_-]+")
    tiles = [t for t in args.tiles.split(",") if t]
    payload = {
        "agent_id": AGENT_ID, "exp_id": args.exp_id, "gpu": args.gpu,
        "timeout_s": args.timeout, "tiles": tiles, "problem": args.problem}
    staged = experiment_files(RUNS_DIR / AGENT_ID / args.exp_id)
    if staged:
        payload["files"] = staged
    endpoint = "/run"
    if args.preflight:
        if len(tiles) != 1 and not args.problem:
            return fail("CPU preflight requires exactly one dev tile.")
        endpoint = "/preflight"
        payload["timeout_s"] = min(args.timeout, 60)
    status, body = request_json(f"{GATEWAY}{endpoint}", "POST", payload)
    if status != 200 or "call_id" not in body:
        print(json.dumps({"submitted": False, "status": status, **body}))
        _zs_result({"status": "submit_failed", "error": body.get("error")})
        return 1
    call_id = body["call_id"]
    print(json.dumps({"submitted": True, "call_id": call_id}))
    deadline = time.time() + payload["timeout_s"] + 300
    while time.time() < deadline:
        time.sleep(EXPERIMENT_POLL_SECONDS)
        status, body = request_json(f"{GATEWAY}/run/{call_id}")
        if status == 200:
            _print_missing(body)
            print(json.dumps(body, indent=2))
            _zs_result(body, call_id)
            return 0 if body.get("status") == "ok" else 1
        if status not in (202, 0):
            print(json.dumps({"status": status, **body}))
            _zs_result({"status": body.get("status", status), "error": body.get("error")}, call_id)
            return 1
    print(json.dumps({"error": "timed out polling", "call_id": call_id}))
    _zs_result({"status": "timeout", "error": "timed out polling"}, call_id)
    return 1


def register(subparsers) -> None:
    p = subparsers.add_parser("experiment", help="run an experiment on the lab GPU gateway")
    sub = p.add_subparsers(dest="exp_cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--exp-id", required=True)
    r.add_argument("--gpu", default="L4")
    r.add_argument("--timeout", type=int, default=900)
    r.add_argument("--tiles", default="")
    r.add_argument("--problem", default=PROBLEM,
                   help="non-city problem (skips tile checks; no --tiles needed)")
    r.add_argument("--preflight", action="store_true",
                   help="Run one dev tile on CPU with ZEROSEARCH_PREFLIGHT=1 and scratch outputs")
    s = sub.add_parser("status")
    s.add_argument("call_id")
    p.set_defaults(fn=cmd_experiment)
