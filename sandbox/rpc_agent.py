"""Unattended Pi runner (runs inside the sandbox, stdlib only).

`pi --print` exits as soon as the prompt settles, so a background job can never wake it.
This drives `pi --mode rpc` instead and keeps the process alive until the agent has
settled AND none of its background jobs are still running.

Exit codes: 0 finished, 1 Pi or model error, 2 deadline reached.
"""

import argparse
import json
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

JOBS_DIR = Path.home() / ".pi" / "agent" / "background-jobs"
# Must exceed the extension's 1 s job poll, so a just-finished job still gets to wake the session.
QUIET_SECONDS = 5
DEFAULT_MAX_SECONDS = 25 * 60
EXIT_OK, EXIT_ERROR, EXIT_DEADLINE = 0, 1, 2
DIALOG_METHODS = {"select", "confirm", "input", "editor"}


def send(process: subprocess.Popen, command: dict) -> None:
    process.stdin.write(json.dumps(command).encode() + b"\n")
    process.stdin.flush()


def read_records(process: subprocess.Popen, records: queue.Queue) -> None:
    # Binary readline splits on LF only, as the RPC framing requires.
    for line in iter(process.stdout.readline, b""):
        records.put(line)
    records.put(None)


def read_text(path: Path) -> str:
    if not path.exists():
        return ""
    return path.read_text().strip()


def has_running_jobs(session_id: str) -> bool:
    if not JOBS_DIR.is_dir():
        return False
    return any(
        read_text(job / "owner") == session_id and read_text(job / "status") == "running"
        for job in JOBS_DIR.iterdir()
    )


def final_text(message: dict) -> str:
    return "".join(block.get("text", "") for block in message.get("content", []) if block.get("type") == "text")


def drive(process: subprocess.Popen, records: queue.Queue, prompt: str, events_file, max_seconds: int) -> int:
    deadline = time.monotonic() + max_seconds
    last_active = time.monotonic()
    session_id = ""
    busy = True
    last_assistant: dict = {}
    send(process, {"id": "state", "type": "get_state"})

    while time.monotonic() < deadline:
        if busy or (session_id and has_running_jobs(session_id)):
            last_active = time.monotonic()
        if time.monotonic() - last_active >= QUIET_SECONDS:
            print(final_text(last_assistant))
            if last_assistant.get("stopReason") in ("error", "aborted", "length"):
                print(f"stopReason={last_assistant['stopReason']} {last_assistant.get('errorMessage', '')}", file=sys.stderr)
                return EXIT_ERROR
            return EXIT_OK

        try:
            line = records.get(timeout=1)
        except queue.Empty:
            continue
        if line is None:
            print("pi exited before the run finished", file=sys.stderr)
            return EXIT_ERROR

        events_file.write(line.decode())
        events_file.flush()
        record = json.loads(line)
        kind = record.get("type")

        if kind == "response" and not record.get("success"):
            print(f"command {record.get('command')} failed: {record.get('error')}", file=sys.stderr)
            return EXIT_ERROR
        if kind == "response" and record.get("id") == "state":
            session_id = record["data"]["sessionId"]
            send(process, {"id": "prompt", "type": "prompt", "message": prompt})
            continue
        if kind == "response" and record.get("id") == "prompt":
            busy = record["data"].get("disposition") != "handled"
            continue
        if kind == "agent_start":
            busy = True
            continue
        if kind == "agent_settled":
            busy = False
            continue
        if kind == "message_end" and record["message"].get("role") == "assistant":
            last_assistant = record["message"]
            continue
        # Nobody is there to answer a dialog; cancel it so the run cannot hang on it.
        if kind == "extension_ui_request" and record.get("method") in DIALOG_METHODS:
            send(process, {"type": "extension_ui_response", "id": record["id"], "cancelled": True})

    print(f"deadline of {max_seconds}s reached", file=sys.stderr)
    return EXIT_DEADLINE


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--events", default="/tmp/pi-events.jsonl", help="JSONL log of every RPC record")
    parser.add_argument("--max-seconds", type=int, default=DEFAULT_MAX_SECONDS)
    args, pi_args = parser.parse_known_args()

    process = subprocess.Popen(["pi", "--mode", "rpc", *pi_args], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    records: queue.Queue = queue.Queue()
    threading.Thread(target=read_records, args=(process, records), daemon=True).start()
    with open(args.events, "w") as events_file:
        code = drive(process, records, args.prompt, events_file, args.max_seconds)
    process.terminate()
    process.wait(timeout=30)
    return code


if __name__ == "__main__":
    sys.exit(main())
