"""zs kaggle submit|list: spend a Kaggle submission through the zslab-kaggle bridge.

Talks to `kaggle_url` from /opt/zslab/config.json (zslib.KAGGLE), token from
ZEROSEARCH_TOKEN. `submit` sends {agent_id, path, message}; the bridge enforces
Kaggle's daily cap and polls until the submission is scored.
"""

import json
import os
from pathlib import Path

from zslib import AGENT_ID, KAGGLE, fail, request_json

RUNS_DIR = Path(os.environ.get("ZS_RUNS_DIR", "/runs"))


def _absolute(path: str) -> str:
    candidate = Path(path).expanduser()
    if candidate.is_absolute():
        return str(candidate)
    return str((Path.cwd() / candidate).resolve())


def cmd_kaggle(args) -> int:
    if not KAGGLE:
        return fail("kaggle_url not set in /opt/zslab/config.json")
    if args.kaggle_cmd == "list":
        status, body = request_json(f"{KAGGLE}/submissions")
        print(json.dumps(body, indent=2))
        return 0 if status == 200 else 1
    if not AGENT_ID:
        return fail("agent_id not set in /opt/zslab/config.json")
    path = _absolute(args.file)
    if not Path(path).is_file():
        return fail(f"no such file: {path}")
    payload = {"agent_id": AGENT_ID, "path": path, "message": args.message}
    status, body = request_json(f"{KAGGLE}/submit", "POST", payload)
    print(json.dumps(body, indent=2))
    return 0 if status == 200 and body.get("ok") else 1


def register(subparsers) -> None:
    parser = subparsers.add_parser("kaggle", help="Kaggle submissions for the SiClink competition")
    inner = parser.add_subparsers(dest="kaggle_cmd", required=True)
    submit = inner.add_parser("submit", help="submit a prediction file")
    submit.add_argument("file", help="prediction file (under /runs)")
    submit.add_argument("-m", "--message", required=True, help="submission description")
    inner.add_parser("list", help="list our submissions and scores")
    parser.set_defaults(fn=cmd_kaggle)
