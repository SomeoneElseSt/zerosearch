"""`zs runs ls|get` and `zs shared ls|get`: read experiment outputs and shared files.

Ported from orchestrator/zs (`cmd_runs`, `cmd_shared`). The live CLI reads
these through the live hub because a sandbox mount can lag behind what the
gateway wrote. The lab hub's contract has no /runs endpoints, so this version
reads the shared `zerosearch-runs` volume directly (read-only, ZS_RUNS_DIR,
default /runs) -- it never touches the live hub. Files the agent itself wrote
are always visible; a file the gateway staged moments ago may need a retry.

No config or token is needed for the read path.
"""

import json
import os
from pathlib import Path

from zslib import fail

RUNS_DIR = Path(os.environ.get("ZS_RUNS_DIR", "/runs"))


def _safe_rel_path(path: str) -> bool:
    parts = (path or "").split("/")
    return bool(path) and not path.startswith("/") and ".." not in parts and "." not in parts


def _safe_id(value: str) -> bool:
    return bool(value) and "/" not in value and "\\" not in value \
        and ".." not in value and not value.startswith(".")


def cmd_runs(args) -> int:
    agent, exp = args.agent, args.exp
    for part in (agent, exp):
        if not _safe_id(part):
            return fail(f"bad id: {part!r}")
    base = (RUNS_DIR / agent / exp).resolve()
    if not base.is_relative_to(RUNS_DIR.resolve()) or not base.is_dir():
        return fail(f"no run directory {base}")
    if args.runs_cmd == "ls":
        subdir = args.subdir or ""
        if subdir and not _safe_rel_path(subdir):
            return fail(f"bad subdir: {subdir!r}")
        root = base / subdir if subdir else base
        if not root.is_dir():
            return fail(f"no such subdir: {subdir!r}")
        files = sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())
        print(json.dumps({"agent": agent, "exp": exp, "subdir": subdir, "files": files}, indent=2))
        return 0
    path = args.path or ""
    if not _safe_rel_path(path):
        return fail(f"bad path: {path!r}")
    target = (base / path).resolve()
    if not target.is_relative_to(base) or not target.is_file():
        return fail(f"no such file: /runs/{agent}/{exp}/{path}")
    text = target.read_text(errors="replace")
    if args.output:
        out = Path(args.output)
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text)
        except OSError as error:
            return fail(f"could not write {out}: {error}")
        print(json.dumps({"saved": str(out), "bytes": len(text)}))
        return 0
    print(text, end="" if text.endswith("\n") else "\n")
    return 0


def cmd_shared(args) -> int:
    shared = RUNS_DIR / "shared"
    if args.shared_cmd == "ls":
        if not shared.is_dir():
            return fail(f"no shared directory {shared}")
        files = sorted(str(p.relative_to(shared)) for p in shared.rglob("*") if p.is_file())
        print(json.dumps({"files": files}, indent=2))
        return 0
    name = (args.name or "").lstrip("/")
    if not _safe_rel_path(name):
        return fail("shared file name must be relative and must not contain '..'")
    target = (shared / name).resolve()
    if not target.is_relative_to(shared.resolve()) or not target.is_file():
        return fail(f"no such shared file: {name}")
    print(target.read_text(errors="replace"))
    return 0


def register(subparsers) -> None:
    p = subparsers.add_parser("runs", help="read a run's files from /runs")
    sub = p.add_subparsers(dest="runs_cmd", required=True)
    g = sub.add_parser("ls")
    g.add_argument("--agent", required=True)
    g.add_argument("--exp", required=True)
    g.add_argument("--subdir", default="")
    g = sub.add_parser("get")
    g.add_argument("--agent", required=True)
    g.add_argument("--exp", required=True)
    g.add_argument("--path", required=True)
    g.add_argument("-o", "--output", default="")
    p.set_defaults(fn=cmd_runs)

    p = subparsers.add_parser("shared", help="read /runs/shared")
    sub = p.add_subparsers(dest="shared_cmd", required=True)
    sub.add_parser("ls")
    g = sub.add_parser("get")
    g.add_argument("name")
    p.set_defaults(fn=cmd_shared)
