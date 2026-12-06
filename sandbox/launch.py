"""Run one unattended Pi agent in a Modal Sandbox and terminate the sandbox when it is done.

    uv run launch.py --model-id <endpoint hostname> --prompt "..." \
        --volume my-data:/data --volume my-results:/results:rw --skills ./skills

Volumes mount read-only unless suffixed `:rw`. Exit code is the runner's: 0 done, 1 error, 2 deadline.
"""

import argparse
import sys
from pathlib import Path

import modal

import pi_sandbox
from pi_sandbox import AGENT_DIR, RUNNER_PATH

DEFAULT_MAX_SECONDS = 25 * 60
# Time left after the agent's deadline to copy the event log out before Modal kills the sandbox.
SHUTDOWN_MARGIN_SECONDS = 5 * 60
REMOTE_EVENTS_PATH = "/tmp/pi-events.jsonl"


def parse_volume(spec: str) -> tuple[str, modal.Volume]:
    name, mount_path, *mode = spec.split(":")
    volume = modal.Volume.from_name(name)
    return mount_path, volume if mode == ["rw"] else volume.read_only()


def upload_skills(sandbox: modal.Sandbox, skills_dir: Path) -> None:
    for local_file in skills_dir.rglob("*"):
        if not local_file.is_file():
            continue
        remote_file = f"{AGENT_DIR}/skills/{local_file.relative_to(skills_dir).as_posix()}"
        sandbox.filesystem.make_directory(remote_file.rsplit("/", 1)[0])
        sandbox.filesystem.copy_from_local(local_file, remote_file)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-id", required=True)
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--volume", action="append", default=[], metavar="NAME:/PATH[:rw]")
    parser.add_argument("--skills", type=Path, help="directory of <skill-name>/SKILL.md folders")
    parser.add_argument("--events-out", type=Path, default=Path("out/events.jsonl"))
    parser.add_argument("--max-seconds", type=int, default=DEFAULT_MAX_SECONDS)
    args = parser.parse_args()

    app = modal.App.lookup(pi_sandbox.APP_NAME, create_if_missing=True)
    with modal.enable_output():
        image = pi_sandbox.build_image().build(app)
    sandbox = pi_sandbox.create_sandbox(
        app,
        image,
        volumes=dict(parse_volume(spec) for spec in args.volume),
        model_id=args.model_id,
        timeout=args.max_seconds + SHUTDOWN_MARGIN_SECONDS,
    )
    print(f"sandbox={sandbox.object_id}", file=sys.stderr, flush=True)
    try:
        if args.skills:
            upload_skills(sandbox, args.skills)
        process = sandbox.exec(
            "python3", RUNNER_PATH,
            "--prompt", args.prompt,
            "--events", REMOTE_EVENTS_PATH,
            "--max-seconds", str(args.max_seconds),
        )
        print(process.stdout.read(), end="")
        print(process.stderr.read(), end="", file=sys.stderr)
        code = process.wait()
        args.events_out.parent.mkdir(parents=True, exist_ok=True)
        sandbox.filesystem.copy_to_local(REMOTE_EVENTS_PATH, args.events_out)
    finally:
        sandbox.terminate(wait=True)
        print(f"terminated {sandbox.object_id}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
