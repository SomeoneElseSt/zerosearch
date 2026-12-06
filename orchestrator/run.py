"""Local driver for the zerosearch orchestrator app.

    uv run --with modal run.py deploy                 # deploy zerosearch-orchestrator
    uv run --with modal run.py start [options]        # spawn a detached run
    uv run --with modal run.py start --resume <id>    # THE restart path: rebuild
                                                    #   state + adopt live sandboxes
    uv run --with modal run.py stop                   # stop the app (all containers)
    uv run --with modal run.py ensure-infra           # create zerosearch-runs vol + token secret

Options for start: --population N --islands N --model-id HOST --hub-url URL
                   --gateway-url URL --deadline-epoch TS --budget-cap USD --dry-run
                   --mode {ga,director}
On --resume, flags left at their defaults are rebuilt from hub state, the
launch record and agent_spawned events; pass a flag to override.
"""

import argparse
import json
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


def resume_rebuild_local(config: dict) -> int:
    """Local read-only reconstruction for `start --resume X --dry-run`:
    hub HTTP + Dict reads only — no remote call, no writes."""
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, os.path.join(here, "..", "sandbox"))
    sys.path.insert(0, here)
    if not os.environ.get("ZEROSEARCH_TOKEN"):
        token_path = os.path.expanduser("~/.config/zerosearch/hub_token")
        if os.path.exists(token_path):
            os.environ["ZEROSEARCH_TOKEN"] = open(token_path).read().strip()
    import core
    import resume
    orch = core.Orchestrator(config)
    print(resume.reconstruct(orch))
    orch._log_adoption_plan()
    return 0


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
        "mode": args.mode,
        "log_path": f"/runs/{launch_id}/orchestrator.log",
    }
    if args.resume:
        config["launch_id"] = args.resume
        config["resume_launch_id"] = args.resume
        config["log_path"] = f"/runs/{args.resume}/orchestrator.log"
        # Flags left at defaults are rebuilt from durable state, not trusted.
        config["_explicit"] = {
            "population": args.population != 2,
            "islands": args.islands != 2,
            "model_ids": bool(model_ids),
            "agent_max_seconds": args.agent_max_seconds != 6 * 3600,
            "budget_cap": args.budget_cap != 30.0,
            "global_budget_cap": args.global_budget_cap != 150.0,
            "deadline_epoch": args.deadline_epoch is not None,
            "checker_model_id": bool(args.checker_model_id),
            "orchestrator_model_id": bool(args.orchestrator_model_id),
        }
        for key, flag in (("population", "population"), ("islands", "islands"),
                          ("agent_max_seconds", "agent_max_seconds"),
                          ("budget_cap", "budget_cap"),
                          ("global_budget_cap", "global_budget_cap"),
                          ("deadline_epoch", "deadline_epoch")):
            if not config["_explicit"][flag]:
                config[key] = None
        if not model_ids:
            config["model_ids"] = None
    if args.dry_run and args.resume:
        return resume_rebuild_local(config)
    if args.dry_run:
        print(json.dumps(config, indent=2))
        return 0
    if not args.hub_url or not args.gateway_url:
        print("Start requires hub and gateway URLs.", file=sys.stderr)
        return 1
    if not args.resume and deadline <= time.time():
        print("Start requires a future deadline.", file=sys.stderr)
        return 1
    if args.preflight and args.population != 2:
        print("Preflight requires two agents.", file=sys.stderr)
        return 1
    import modal

    function = modal.Function.from_name(APP_NAME, FUNCTION_NAME)
    call = function.spawn(config)
    print(json.dumps({"call_id": call.object_id, "config": config}, indent=2))
    print(f"logs: modal app logs {APP_NAME}")
    return 0


def stop() -> int:
    return sh(["modal", "app", "stop", APP_NAME])


def steer(args) -> int:
    """Post an operator_steer event; the running orchestrator forwards it as a
    steer to the target agent(s) on its next poll (~30s)."""
    import urllib.request
    from pathlib import Path
    hub_url = args.hub_url or os.environ.get("ZS_HUB_URL", "")
    token = os.environ.get("ZEROSEARCH_TOKEN") or ""
    if not token:
        try:
            token = Path("~/.config/zerosearch/hub_token").expanduser().read_text().strip()
        except OSError:
            pass
    if not hub_url or not token:
        print("steer needs --hub-url (or ZS_HUB_URL) and a token "
              "(ZEROSEARCH_TOKEN or ~/.config/zerosearch/hub_token)", file=sys.stderr)
        return 1
    body = {
        "t": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "agent_id": "operator", "kind": "operator_steer",
        "payload": {"target": args.target, "message": args.message},
    }
    req = urllib.request.Request(
        hub_url.rstrip("/") + "/events", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "X-Zerosearch-Token": token}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            print(f"steer posted (target={args.target}): {resp.status}")
            return 0
    except Exception as error:
        print(f"steer post failed: {error}", file=sys.stderr)
        return 1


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
    p.add_argument("--resume", default="", metavar="LAUNCH_ID",
                   help="restart on an existing launch: rebuild state from hub+volume, "
                        "adopt live agent sandboxes (flags at defaults are reconstructed)")
    p.add_argument("--mode", choices=["ga", "director"], default="ga",
                   help="orchestrator mode: 'ga' (population loop) or 'director' "
                        "(a main agent directs the population; it has no automatic "
                        "verification/supervisor/backfill)")
    s = sub.add_parser("steer", help="steer a live agent or the main agent: "
                                   "run.py steer --target <agent_id|all|0|1|2|a0|island:1|main> --message '...'")
    s.add_argument("--target", required=True,
                   help="agent_id, 'all', an island (0/1/2, a0, island:1), or 'main' "
                        "(appends to the main agent's next selection prompt)")
    s.add_argument("--message", required=True)
    s.add_argument("--hub-url", default=os.environ.get("ZS_HUB_URL", ""))

    args = parser.parse_args()
    if args.cmd == "ensure-infra":
        return ensure_infra()
    if args.cmd == "deploy":
        return deploy()
    if args.cmd == "stop":
        return stop()
    if args.cmd == "start":
        return start(args)
    if args.cmd == "steer":
        return steer(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
