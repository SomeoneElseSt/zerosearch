#!/usr/bin/env python3
"""Local CLI for the lab runner.

    uv run --with modal lab/runner/launch.py deploy
    uv run --with modal lab/runner/launch.py start --population 1 --hours 0.5 \
        --hub-url <zslab-hub url> --gateway-url <zslab-gateway url>
    uv run --with modal lab/runner/launch.py status
    uv run --with modal lab/runner/launch.py stop --launch lab-abc123

`start` spawns the deployed `zslab-runner.run_launch` function; `status` and
`stop` read/write the `zslab-runner-state` Dict (no hub token needed locally).
"""

import argparse
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

APP_NAME = "zslab-runner"
FUNCTION_NAME = "run_launch"
STATE_DICT = "zslab-runner-state"
APP_PATH = Path(__file__).resolve().parent / "app.py"


def state_dict():
    import modal

    return modal.Dict.from_name(STATE_DICT, create_if_missing=True)


def launch_record(launch_id: str) -> dict:
    return state_dict().get(f"launch:{launch_id}") or {}


def all_launches() -> list:
    state = state_dict()
    records = []
    for key in state.keys():
        if not str(key).startswith("launch:"):
            continue
        record = state.get(key) or {}
        record["launch_id"] = str(key)[len("launch:"):]
        records.append(record)
    return sorted(records, key=lambda record: record.get("started_at") or 0, reverse=True)


def deploy() -> int:
    return subprocess.run(["modal", "deploy", str(APP_PATH)]).returncode


def start(args) -> int:
    import modal

    launch_id = args.launch or f"lab-{secrets.token_hex(3)}"
    config = {
        "launch_id": launch_id,
        "population": args.population,
        "hours": args.hours,
        "model": args.model,
        "hub_url": args.hub_url or os.environ.get("ZS_HUB_URL", ""),
        "gateway_url": args.gateway_url or os.environ.get("ZS_GATEWAY_URL", ""),
        "feed_url": args.feed_url or os.environ.get("ZS_FEED_URL", ""),
        "kaggle_url": args.kaggle_url or os.environ.get("ZS_KAGGLE_URL", ""),
        "problem": args.problem,
        "parent_launch": args.parent_launch,
        "researcher_letter": args.letter,
    }
    if not config["hub_url"]:
        print("start needs --hub-url (or ZS_HUB_URL): the lab hub URL", file=sys.stderr)
        return 1
    function = modal.Function.from_name(APP_NAME, FUNCTION_NAME)
    call = function.spawn(config)
    print(json.dumps({"launch_id": launch_id, "call_id": call.object_id,
                      "config": config}, indent=2))
    print(f"logs: modal app logs {APP_NAME}")
    return 0


def status(args) -> int:
    if args.launch:
        record = launch_record(args.launch)
        print(json.dumps(record or {"launch_id": args.launch, "status": "unknown"}, indent=2))
        return 0
    records = all_launches()
    if not records:
        print("no lab launches recorded")
        return 0
    for record in records:
        print(f"{record.get('launch_id'):<20} {record.get('status', '?'):<9} "
              f"pop={record.get('population', '?')} "
              f"started={record.get('started_at', 0):.0f} "
              f"deadline={record.get('deadline', 0):.0f}")
    return 0


def stop(args) -> int:
    state = state_dict()
    targets = [args.launch] if args.launch else [
        record["launch_id"] for record in all_launches()
        if record.get("status") == "running"]
    if not targets:
        print("no running lab launch to stop", file=sys.stderr)
        return 1
    for launch_id in targets:
        state[f"stop:{launch_id}"] = True
        print(f"stop requested for {launch_id} (the runner retires within ~{15}s)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="lab runner CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("deploy", help="modal deploy lab/runner/app.py")

    p = sub.add_parser("start", help="spawn a lab launch")
    p.add_argument("--population", type=int, default=1)
    p.add_argument("--hours", type=float, default=2.0)
    p.add_argument("--model", default="")
    p.add_argument("--launch", default="", help="launch id (default lab-<6 hex>)")
    p.add_argument("--hub-url", default="")
    p.add_argument("--gateway-url", default="")
    p.add_argument("--feed-url", default="")
    p.add_argument("--problem", default="",
                   help="problem name under lab/problems/ (default: PROBLEM.md)")
    p.add_argument("--kaggle-url", default="",
                   help="zslab-kaggle URL for `zs kaggle` (Kaggle problems)")
    p.add_argument("--parent-launch", default="",
                   help="join this launch: no director, researchers take its tasks")
    p.add_argument("--letter", default="", help="researcher id letter (default r, or h for a helper)")

    p = sub.add_parser("status", help="show launches")
    p.add_argument("--launch", default="")

    p = sub.add_parser("stop", help="ask a launch to retire its agents")
    p.add_argument("--launch", default="")

    args = parser.parse_args()
    if args.cmd == "deploy":
        return deploy()
    if args.cmd == "start":
        return start(args)
    if args.cmd == "status":
        return status(args)
    return stop(args)


if __name__ == "__main__":
    sys.exit(main())
