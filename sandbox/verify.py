"""Check that Pi runs headless in a Modal Sandbox. Prints PASS/FAIL with evidence.

    uv run verify.py                       # checks that need no model (no token spend)
    uv run verify.py --model-id <hostname> # also runs the model-backed checks
"""

import argparse
import io
import json
import secrets
import shlex
import sys

import modal

import pi_sandbox
from pi_sandbox import AGENT_DIR, RUNNER_PATH, run

VOLUME_NAME = "zerosearch-pi-verify"
VOLUME_MOUNT = "/data"
SKILL_NAME = "zerosearch-verify"
JOB_SLEEP_SECONDS = 20
# Pi drops the reply of a slow RPC command if stdin closes first, so hold it open this long.
RPC_HOLD_SECONDS = 5
EVENTS_PATH = "/tmp/pi-events.jsonl"


def report(results: list[bool], name: str, passed: bool, evidence: str) -> None:
    results.append(passed)
    print(f"[{'PASS' if passed else 'FAIL'}] {name}\n       {evidence.strip()[:600]}", flush=True)


def parse_jsonl(text: str) -> list[dict]:
    return [json.loads(line) for line in text.splitlines() if line.startswith("{")]


def rpc(sandbox: modal.Sandbox, command: dict) -> tuple[int, dict, str]:
    """One model-free RPC command. Closing stdin makes Pi exit."""
    shell = f"(echo {shlex.quote(json.dumps(command))}; sleep {RPC_HOLD_SECONDS}) | pi --mode rpc --no-session"
    code, stdout, stderr = run(sandbox, shell)
    response = next((r for r in parse_jsonl(stdout) if r.get("type") == "response"), {})
    return code, response, stderr


def tool_calls(records: list[dict], tool: str) -> list[dict]:
    return [r for r in records if r.get("type") == "tool_execution_start" and r.get("toolName") == tool]


def write_test_skill(sandbox: modal.Sandbox, code_word: str) -> str:
    path = f"{AGENT_DIR}/skills/{SKILL_NAME}/SKILL.md"
    content = (
        f"---\nname: {SKILL_NAME}\n"
        "description: Gives the zerosearch verification code. Use when asked for the verification code.\n"
        f"---\n\nThe zerosearch verification code is `{code_word}`.\n"
    )
    sandbox.filesystem.make_directory(f"{AGENT_DIR}/skills/{SKILL_NAME}")
    sandbox.filesystem.write_text(content, path)
    return path


def check_without_model(sandbox: modal.Sandbox, results: list[bool], skill_path: str, marker: str) -> None:
    code, stdout, stderr = run(sandbox, "pi --version; node --version; python3 --version")
    version_ok = code == 0 and pi_sandbox.PI_VERSION in stdout + stderr
    report(results, "1. pi installed in image", version_ok, " | ".join((stdout + stderr).split("\n")))

    code, response, stderr = rpc(sandbox, {"id": "s", "type": "get_state"})
    session_id = response.get("data", {}).get("sessionId")
    report(results, "2. RPC mode starts headless", code == 0 and bool(session_id), f"sessionId={session_id} stderr={stderr!r}")

    code, _, _ = run(sandbox, f"test -d {AGENT_DIR}/background-jobs")
    report(results, "4a. background-jobs extension loads and runs session_start", code == 0 and "extension" not in stderr.lower(), f"{AGENT_DIR}/background-jobs exists={code == 0}, no extension errors on stderr")

    _, response, _ = rpc(sandbox, {"id": "c", "type": "get_commands"})
    commands = response.get("data", {}).get("commands", [])
    skill = next((c for c in commands if c["name"] == f"skill:{SKILL_NAME}"), None)
    listed = skill is not None and skill["sourceInfo"]["path"] == skill_path
    report(results, "5a. skill in skills dir is discovered", listed, json.dumps(skill))

    _, response, _ = rpc(sandbox, {"id": "b", "type": "bash", "command": f"cat {VOLUME_MOUNT}/marker.txt"})
    output = response.get("data", {}).get("output", "")
    report(results, "6a. Volume readable by Pi's RPC bash command", marker in output, f"output={output!r}")


def check_with_model(sandbox: modal.Sandbox, results: list[bool], code_word: str, marker: str) -> None:
    expected = f"PI_OK_{secrets.token_hex(4)}"
    code, stdout, stderr = run(sandbox, f"pi -p --no-session {shlex.quote(f'Reply with exactly: {expected}')} < /dev/null")
    report(results, "3. print mode one-shot against Modal endpoint", code == 0 and expected in stdout, f"exit={code} stdout={stdout!r} stderr={stderr!r}")

    job_marker = f"done-{secrets.token_hex(4)}"
    wake_prompt = (
        f"Call background_run with the command `sleep {JOB_SLEEP_SECONDS}; echo {job_marker}`. "
        "Then end your turn immediately without calling any other tool. "
        "When you are woken by the job's result, reply with WOKE followed by the job output."
    )

    _, stdout, _ = run(sandbox, f"pi --mode json -p --no-session {shlex.quote(wake_prompt)} < /dev/null")
    records = parse_jsonl(stdout)
    woke_in_print = any(r.get("message", {}).get("customType") == "background-job" for r in records)
    report(results, "4b. print mode does NOT wake (expected limitation)", bool(tool_calls(records, "background_run")) and not woke_in_print, f"background_run called={bool(tool_calls(records, 'background_run'))} wake message seen={woke_in_print}")

    code, stdout, stderr = run(sandbox, f"time python3 {RUNNER_PATH} --events {EVENTS_PATH} --prompt {shlex.quote(wake_prompt)}")
    records = parse_jsonl(sandbox.filesystem.read_text(EVENTS_PATH))
    wake_messages = [r for r in records if r.get("type") == "message_end" and r["message"].get("customType") == "background-job"]
    runs = sum(r.get("type") == "agent_start" for r in records)
    woke = code == 0 and len(wake_messages) > 0 and runs >= 2 and job_marker in stdout
    report(results, "4c. RPC runner: background job wakes the headless session", woke, f"exit={code} agent runs={runs} wake messages={len(wake_messages)} final={stdout!r} {stderr.strip()!r}")

    skill_prompt = "What is the zerosearch verification code? Use your skills. Reply with the code only."
    code, stdout, stderr = run(sandbox, f"python3 {RUNNER_PATH} --events {EVENTS_PATH} --prompt {shlex.quote(skill_prompt)}")
    reads = [json.dumps(r["args"]) for r in tool_calls(parse_jsonl(sandbox.filesystem.read_text(EVENTS_PATH)), "read")]
    report(results, "5b. model loads and follows the skill", code_word in stdout, f"final={stdout!r} reads={reads} {stderr!r}")

    volume_prompt = f"Use the bash tool to run `cat {VOLUME_MOUNT}/marker.txt` and reply with its exact output."
    code, stdout, stderr = run(sandbox, f"python3 {RUNNER_PATH} --events {EVENTS_PATH} --prompt {shlex.quote(volume_prompt)}")
    calls = [r["args"].get("command") for r in tool_calls(parse_jsonl(sandbox.filesystem.read_text(EVENTS_PATH)), "bash")]
    report(results, "6b. model's bash tool reads the Volume", marker in stdout and bool(calls), f"bash calls={calls} final={stdout!r} {stderr!r}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-id", help="Modal Shared Endpoint hostname")
    args = parser.parse_args()

    marker = f"volume-marker-{secrets.token_hex(4)}"
    code_word = f"CODE-{secrets.token_hex(4)}"
    volume = modal.Volume.from_name(VOLUME_NAME, create_if_missing=True)
    with volume.batch_upload(force=True) as batch:
        batch.put_file(io.BytesIO(f"{marker}\n".encode()), "/marker.txt")

    app = modal.App.lookup(pi_sandbox.APP_NAME, create_if_missing=True)
    with modal.enable_output():
        image = pi_sandbox.build_image().build(app)
    print(f"image={image.object_id}")

    sandbox = pi_sandbox.create_sandbox(app, image, volumes={VOLUME_MOUNT: volume.read_only()}, model_id=args.model_id)
    print(f"sandbox={sandbox.object_id}", flush=True)
    results: list[bool] = []
    try:
        skill_path = write_test_skill(sandbox, code_word)
        check_without_model(sandbox, results, skill_path, marker)
        if args.model_id:
            check_with_model(sandbox, results, code_word, marker)
    finally:
        sandbox.terminate(wait=True)
        modal.Volume.objects.delete(VOLUME_NAME, allow_missing=True)
        print(f"terminated {sandbox.object_id}; deleted test volume {VOLUME_NAME}")

    print(f"{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
