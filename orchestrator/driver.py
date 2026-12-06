"""Bidirectional unattended Pi driver (runs inside the sandbox, stdlib only).

Extends sandbox/rpc_agent.py: instead of one prompt then exit, this keeps the Pi
session alive and speaks a small JSONL protocol with the orchestrator.

stdin  (one JSON object per line, from the orchestrator):
  {"cmd": "prompt", "message": "..."}       start a new turn (or queue if busy)
  {"cmd": "steer", "message": "..."}        nudge mid-turn (delivered after current tool calls)
  {"cmd": "follow_up", "message": "..."}    queue behind the current turn
  {"cmd": "abort"}                          abort the current operation
  {"cmd": "new_session"}                    wipe context, keep process
  {"cmd": "shutdown"}                       exit 0
  {"cmd": "ping"}                           reply {"driver": "pong"}

stdout (one JSON object per line, to the orchestrator):
  every Pi RPC record is forwarded verbatim, plus driver records:
  {"driver": "ready", "session_id": ...}
  {"driver": "settled", "text": "...", "stop_reason": "...", "idle": true|false}
  {"driver": "heartbeat", "busy": bool}
  {"driver": "pong"}
  {"driver": "error", "message": "..."}

Exit codes: 0 clean shutdown, 1 pi/model error, 2 internal deadline.
"""

import json
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

JOBS_DIR = Path.home() / ".pi" / "agent" / "background-jobs"
QUIET_SECONDS = 5
HEARTBEAT_SECONDS = 15
DIALOG_METHODS = {"select", "confirm", "input", "editor"}
EXIT_OK, EXIT_ERROR, EXIT_DEADLINE = 0, 1, 2

# On a rate-limited auto-retry against the Modal provider, fail over to SubQ once.
RATE_LIMIT_MARKERS = ("429", "rate limit", "rate_limit", "ratelimit", "too many",
                      "overload", "quota", "throttl")
FAILOVER_PROVIDER = "subq"
FAILOVER_MODEL = "subq-savant-latest"


def emit(record: dict) -> None:
    sys.stdout.write(json.dumps(record) + "\n")
    sys.stdout.flush()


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
    return "".join(b.get("text", "") for b in message.get("content", []) if b.get("type") == "text")


class PiDriver:
    def __init__(self, max_seconds: int, model_name: str = "", session: str = ""):
        argv = ["pi", "--mode", "rpc"]
        if session:
            argv += ["--session", session]
        self.pi = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        self.records: queue.Queue = queue.Queue()
        self.commands: queue.Queue = queue.Queue()
        self.deadline = time.monotonic() + max_seconds
        self.session_id = ""
        self.busy = False
        self.last_active = time.monotonic()
        self.last_heartbeat = time.monotonic()
        self.last_assistant: dict = {}
        self.was_busy = False
        self.error: str | None = None
        self.shutdown = False
        self.stdin_closed = False
        self.model_name = model_name
        self.turns = 0
        self.switched = False
        self.pending_continue = False
        # A prompt we sent whose turn has not settled yet: the next prompt must
        # be a followUp even if the agent_start record has not arrived yet.
        self.prompt_inflight = False

    def send_pi(self, command: dict) -> None:
        self.pi.stdin.write(json.dumps(command).encode() + b"\n")
        self.pi.stdin.flush()

    def read_pi(self) -> None:
        for line in iter(self.pi.stdout.readline, b""):
            self.records.put(line)
        self.records.put(None)

    def read_stdin(self) -> None:
        for line in sys.stdin:
            line = line.strip()
            if line:
                self.commands.put(line)
        self.commands.put(None)

    def handle_command(self, raw: str) -> None:
        try:
            command = json.loads(raw)
        except json.JSONDecodeError:
            emit({"driver": "error", "message": f"bad command json: {raw[:200]}"})
            return
        cmd = command.get("cmd")
        if cmd == "prompt":
            request = {"type": "prompt", "message": command["message"]}
            # Pi rejects a prompt while it is processing unless we say how to
            # queue it ("Agent is already processing..."). busy can lag behind
            # Pi, so also treat an unsettled prompt of ours as busy.
            if self.busy or self.prompt_inflight:
                request["streamingBehavior"] = command.get("streaming_behavior", "followUp")
            self.prompt_inflight = True
            self.send_pi(request)
        elif cmd == "steer":
            if self.busy or self.prompt_inflight:
                self.send_pi({"type": "steer", "message": command["message"]})
            else:
                # No active turn: Pi rejects a steer, deliver it as a prompt.
                self.prompt_inflight = True
                self.send_pi({"type": "prompt", "message": command["message"]})
        elif cmd == "follow_up":
            self.send_pi({"type": "follow_up", "message": command["message"]})
        elif cmd == "abort":
            self.send_pi({"type": "abort"})
        elif cmd == "new_session":
            self.send_pi({"type": "new_session"})
        elif cmd == "ping":
            emit({"driver": "pong"})
        elif cmd == "shutdown":
            self.shutdown = True
        else:
            emit({"driver": "error", "message": f"unknown cmd {cmd}"})

    def handle_record(self, record: dict) -> None:
        emit(record)
        kind = record.get("type")
        if kind == "response" and not record.get("success"):
            self.error = f"command {record.get('command')} failed: {record.get('error')}"
            return
        if kind == "response" and record.get("command") == "get_state":
            self.session_id = record["data"]["sessionId"]
            emit({"driver": "ready", "session_id": self.session_id})
            return
        if kind == "response" and record.get("command") == "new_session":
            self.last_assistant = {}
            return
        if kind == "agent_start":
            self.busy = True
            self.last_active = time.monotonic()
            return
        if kind == "agent_settled":
            self.busy = False
            self.prompt_inflight = False
            self.turns += 1
            return
        if kind == "auto_retry_start":
            self.last_active = time.monotonic()
            self._maybe_failover(record)
            return
        if kind == "message_end" and record["message"].get("role") == "assistant":
            self.last_assistant = record["message"]
            return
        if kind in ("message_start", "message_update", "tool_call", "tool_result", "agent_progress"):
            self.last_active = time.monotonic()
            return
        if kind == "extension_ui_request" and record.get("method") in DIALOG_METHODS:
            self.send_pi({"type": "extension_ui_response", "id": record["id"], "cancelled": True})

    def _maybe_failover(self, record: dict) -> None:
        if self.switched:
            return
        message = str(record.get("errorMessage", ""))
        if not any(m in message.lower() for m in RATE_LIMIT_MARKERS):
            return
        self.switched = True
        self.pending_continue = True
        emit({"driver": "provider_switch", "from": self.model_name,
              "to": FAILOVER_MODEL, "reason": message[:300], "turn": self.turns})
        # abort_retry clears the retry loop; set_model keeps full history in-session;
        # the re-prompt below resumes the turn on the overflow provider.
        self.send_pi({"type": "abort_retry"})
        self.send_pi({"type": "set_model", "provider": FAILOVER_PROVIDER,
                      "modelId": FAILOVER_MODEL})

    def run(self) -> int:
        threading.Thread(target=self.read_pi, daemon=True).start()
        threading.Thread(target=self.read_stdin, daemon=True).start()
        self.send_pi({"type": "get_state"})

        while not self.shutdown:
            if time.monotonic() >= self.deadline:
                emit({"driver": "error", "message": "deadline reached"})
                return EXIT_DEADLINE
            if self.error:
                emit({"driver": "error", "message": self.error})
                return EXIT_ERROR
            if self.busy or (self.session_id and has_running_jobs(self.session_id)):
                self.last_active = time.monotonic()

            now = time.monotonic()
            if now - self.last_heartbeat >= HEARTBEAT_SECONDS:
                emit({"driver": "heartbeat", "busy": self.busy})
                self.last_heartbeat = now
            if self.was_busy and not self.busy:
                emit(
                    {
                        "driver": "settled",
                        "text": final_text(self.last_assistant),
                        "stop_reason": self.last_assistant.get("stopReason", ""),
                        "idle": not self.session_id or not has_running_jobs(self.session_id),
                    }
                )
                if self.pending_continue:
                    self.pending_continue = False
                    self.send_pi({"type": "prompt",
                                  "message": "Continue where you left off."})
                elif (self.last_assistant.get("stopReason") in ("error", "aborted", "length")
                        and not self.switched):
                    emit(
                        {
                            "driver": "error",
                            "message": f"stopReason={self.last_assistant['stopReason']} "
                            f"{self.last_assistant.get('errorMessage', '')}",
                        }
                    )
                    return EXIT_ERROR
            self.was_busy = self.busy

            try:
                line = self.records.get(timeout=0.5)
            except queue.Empty:
                line = "skip"
            if line is None:
                emit({"driver": "error", "message": "pi exited"})
                return EXIT_ERROR
            if isinstance(line, bytes):
                self.handle_record(json.loads(line))

            try:
                raw = self.commands.get(timeout=0)
            except queue.Empty:
                raw = "skip"
            if raw is None:
                # Orchestrator closed stdin: keep running while busy, then exit once idle.
                self.stdin_closed = True
            elif raw != "skip":
                self.handle_command(raw)
            if self.stdin_closed and not self.busy:
                return EXIT_OK

        return EXIT_OK

    def close(self) -> None:
        self.pi.terminate()
        try:
            self.pi.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.pi.kill()


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--max-seconds", type=int, default=6 * 3600)
    parser.add_argument("--model-name", default="")
    parser.add_argument("--session", default="",
                        help="pi session file path or id to resume (orchestrator restart)")
    args = parser.parse_args()
    driver = PiDriver(args.max_seconds, args.model_name, args.session)
    try:
        return driver.run()
    finally:
        driver.close()


if __name__ == "__main__":
    sys.exit(main())
