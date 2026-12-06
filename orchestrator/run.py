"""Local driver for the zerosearch orchestrator app.

    uv run --with modal run.py deploy                 # deploy zerosearch-orchestrator
    uv run --with modal run.py start [options]        # spawn a detached run
    uv run --with modal run.py stop                   # stop the app (all containers)
    uv run --with modal run.py ensure-infra           # create zerosearch-runs vol + token secret

Options for start: --population N --islands N --model-id HOST --hub-url URL
                   --gateway-url URL --deadline-epoch TS --budget-cap USD --dry-run
"""

import argparse
import json
import math
import os
import secrets as pysecrets
import subprocess
import sys
import time
import uuid

APP_NAME = "zerosearch-orchestrator"
FUNCTION_NAME = "run_orchestrator"
RUNS_VOLUME = "zerosearch-runs"
TOKEN_SECRET = "zerosearch-token"
DEFAULT_MODEL_ID = "stiven-martinez--ep-zerosearch-ds41-flash-server.us-west.modal.direct"
# Kimi K3.1 Pro shared endpoint — main agent selection only, never in --model-ids.
DEFAULT_ORCH_MODEL_ID = "stiven-martinez--ep-zerosearch-orch-kimi-server.us-west.modal.direct"
DEFAULT_DEADLINE = "2026-12-06T11:00:00-08:00"


def sh(args: list[str]) -> int:
    return subprocess.run(args).returncode


def ensure_infra() -> int:
    code = subprocess.run(
        ["uv", "run", "--with", "modal", "python", "-c", (
            "import modal; "
            f"modal.Volume.from_name('{RUNS_VOLUME}', create_if_missing=True, version=2); "
            f"print('volume {RUNS_VOLUME} ok')"
        )],
        cwd=os.path.dirname(os.path.abspath(__file__)),
    ).returncode
    if code != 0:
        return code
    # Secret: create only if missing (hub owns its value; do not overwrite).
    check = subprocess.run(
        ["uv", "run", "--with", "modal", "python", "-c",
         f"import modal; modal.Secret.from_name('{TOKEN_SECRET}').keys()"],
        capture_output=True, text=True,
    )
    if check.returncode == 0:
        print(f"secret {TOKEN_SECRET} exists")
        return 0
    token = pysecrets.token_urlsafe(24)
    code = sh(["modal", "secret", "create", TOKEN_SECRET, f"ZEROSEARCH_TOKEN={token}"])
    if code == 0:
        print(f"created secret {TOKEN_SECRET}; token value printed once for hub wiring:")
        print(token)
    return code


def deploy() -> int:
    return sh(["modal", "deploy", os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py")])


def start(args) -> int:
    deadline = args.deadline_epoch
    if deadline is None:
        import datetime
        deadline = datetime.datetime.fromisoformat(DEFAULT_DEADLINE).timestamp()
    model_ids = [m.strip() for m in args.model_ids.split(",") if m.strip()]
    launch_id = uuid.uuid4().hex
    config = {
        "launch_id": launch_id,
        "population": args.population,
        "islands": args.islands,
        "model_id": args.model_id,
        "model_ids": model_ids or [args.model_id],
        "checker_model_id": args.checker_model_id or (model_ids or [args.model_id])[0],
        "orchestrator_model_id": args.orchestrator_model_id or DEFAULT_ORCH_MODEL_ID,
        "global_budget_cap": args.global_budget_cap,
        "hub_url": args.hub_url,
        "gateway_url": args.gateway_url,
        "budget_cap": args.budget_cap,
        "agent_max_seconds": args.agent_max_seconds,
        "deadline_epoch": deadline,
        "dry_run": args.dry_run,
        "preflight": args.preflight,
        "log_path": f"/runs/{launch_id}/orchestrator.log",
    }
    if args.dry_run:
        print(json.dumps(config, indent=2))
        return 0
    if not args.hub_url or not args.gateway_url or deadline <= time.time():
        print("Start requires hub and gateway URLs and a future deadline.", file=sys.stderr)
        return 1
    if any(not math.isfinite(cap) or cap <= 0 for cap in (args.budget_cap, args.global_budget_cap)):
        print("Budget caps must be positive finite amounts.", file=sys.stderr)
        return 1
    if args.preflight and (args.population != 2 or args.global_budget_cap > 10):
        print("Preflight requires two agents and a global cap of at most $10.", file=sys.stderr)
        return 1
    import modal

    function = modal.Function.from_name(APP_NAME, FUNCTION_NAME)
    call = function.spawn(config)
    print(json.dumps({"call_id": call.object_id, "config": config}, indent=2))
    print(f"logs: modal app logs {APP_NAME}")
    return 0


def stop() -> int:
    return sh(["modal", "app", "stop", APP_NAME])


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ensure-infra")
    sub.add_parser("deploy")
    sub.add_parser("stop")
    p = sub.add_parser("start")
    p.add_argument("--population", type=int, default=2)
    p.add_argument("--islands", type=int, default=2)
    p.add_argument("--model-id", default=DEFAULT_MODEL_ID)
    p.add_argument("--model-ids", default="",
                   help="comma list of endpoint hostnames to spread agents over")
    p.add_argument("--checker-model-id", default="")
    p.add_argument("--orchestrator-model-id", default="",
                   help="endpoint hostname for main agent selection only (Kimi K3.1 Pro)")
    p.add_argument("--global-budget-cap", type=float, default=150.0,
                   help="killswitch + attention threshold for total gateway spend")
    p.add_argument("--hub-url", default=os.environ.get("ZS_HUB_URL", ""))
    p.add_argument("--gateway-url", default=os.environ.get("ZS_GATEWAY_URL", ""))
    p.add_argument("--budget-cap", type=float, default=30.0)
    p.add_argument("--agent-max-seconds", type=int, default=6 * 3600)
    p.add_argument("--deadline-epoch", type=float, default=None)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--preflight", action="store_true", help="two agents sharing one gateway L4 slot")

    args = parser.parse_args()
    if args.cmd == "ensure-infra":
        return ensure_infra()
    if args.cmd == "deploy":
        return deploy()
    if args.cmd == "stop":
        return stop()
    if args.cmd == "start":
        return start(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
