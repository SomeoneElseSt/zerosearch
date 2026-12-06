"""One Pi agent in a Modal Sandbox for the lab runner.

Adapted from `orchestrator/core.py` (`Agent`): sandbox creation, lab tooling
install, driver launch, the JSONL record reader, steering and session
persistence. The lab differences are the `/opt/zslab` layout, the lab hub
config file and the `zslab` session volume.
"""

import json
import queue
import threading
import time
from pathlib import Path

import modal

from pi_config import pi_config_files

LAB_REMOTE = "/opt/zslab"
AGENT_IMAGE_DIR = "/opt/pi"
AGENT_DIR = "/root/.pi/agent"
ZS_PATH = "/usr/local/bin/zs"
RUNS_DIR = Path("/runs")
RUNS_VOLUME = "zerosearch-runs"
DATA_VOLUME = "cityzero-sf"
TOKEN_SECRET = "zerosearch-token"
PROXY_SECRET_NAME = "pi-modal-proxy-token"
OPTIONAL_SECRETS = ("subq-api", "perplexity-api")
SANDBOX_CPU = 1.0
SANDBOX_MEMORY_MIB = 2048
SANDBOX_TIMEOUT_MARGIN_SECONDS = 30 * 60
SHUTDOWN_GRACE_SECONDS = 15


def iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def optional_secret(name: str, log):
    try:
        return modal.Secret.from_name(name)
    except Exception:
        log(f"secret {name} missing")
        return None


class RunnerAgent:
    def __init__(self, agent_id: str, role: str, prompt: str, model_id: str,
                 config: dict, image: modal.Image, log, max_seconds: int,
                 launch_id: str = ""):
        self.id = agent_id
        self.role = role
        self.prompt = prompt
        self.model_id = model_id
        self.config = config
        self.image = image
        self.log = log
        self.max_seconds = max_seconds
        self.launch_id = launch_id

        self.sandbox: modal.Sandbox | None = None
        self.sandbox_id = ""
        self.session_id = ""
        self.started_at = time.time()
        self.proc = None
        self.records: queue.Queue = queue.Queue()
        self.state = "starting"  # starting|running|done|stopped|error
        self.stop_reason = ""
        self.exit_code: int | None = None
        self.turns = 0

    # ---- lifecycle ------------------------------------------------------

    def start(self) -> bool:
        try:
            self._create_sandbox()
            self._install_tooling()
            self._launch_driver()
        except Exception as error:
            self.state = "error"
            self.stop_reason = f"start failed: {error}"
            self.log(f"[{self.id}] start failed: {error}")
            return False
        self.state = "running"
        self.send({"cmd": "prompt", "message": self.prompt})
        return True

    def _create_sandbox(self) -> None:
        app = modal.App.lookup("zslab-runner", create_if_missing=True)
        secrets = [modal.Secret.from_name(PROXY_SECRET_NAME)]
        for name in (TOKEN_SECRET,) + OPTIONAL_SECRETS:
            secret = optional_secret(name, self.log)
            if secret is not None:
                secrets.append(secret)
        volumes = {"/runs": modal.Volume.from_name(RUNS_VOLUME, create_if_missing=True)}
        try:
            volumes["/data"] = modal.Volume.from_name(DATA_VOLUME).read_only()
        except Exception:
            self.log(f"[{self.id}] {DATA_VOLUME} mount skipped")
        self.sandbox = modal.Sandbox.create(
            app=app, image=self.image,
            timeout=self.max_seconds + SANDBOX_TIMEOUT_MARGIN_SECONDS,
            cpu=SANDBOX_CPU, memory=SANDBOX_MEMORY_MIB,
            secrets=secrets, volumes=volumes, name=self.id,
            tags={"zs-agent": self.id, "zs-launch": self.launch_id, "zs-lab": "runner"},
        )
        self.sandbox_id = self.sandbox.object_id
        for path, content in pi_config_files(self.model_id).items():
            self.sandbox.filesystem.write_text(content, path)

    def _install_tooling(self) -> None:
        fs = self.sandbox.filesystem
        fs.write_text(json.dumps(self.config), f"{LAB_REMOTE}/config.json")
        script = f"""
set -e
chmod +x {LAB_REMOTE}/zs/zs
ln -sf {LAB_REMOTE}/zs/zs {ZS_PATH}
mkdir -p {AGENT_DIR}/extensions {AGENT_DIR}/skills
if [ -d {LAB_REMOTE}/agent/extensions ]; then
  cp -f {LAB_REMOTE}/agent/extensions/*.ts {AGENT_DIR}/extensions/ 2>/dev/null || true
fi
if [ -d {LAB_REMOTE}/loop/skills ]; then
  cp -r {LAB_REMOTE}/loop/skills/. {AGENT_DIR}/skills/
fi
"""
        process = self.sandbox.exec("bash", "-c", script)
        code = process.wait()
        if code != 0:
            raise RuntimeError(f"tooling install exited {code}")

    def _launch_driver(self) -> None:
        argv = ["python3", f"{LAB_REMOTE}/runner/driver.py",
                "--max-seconds", str(self.max_seconds),
                "--model-name", self.model_id]
        self.proc = self.sandbox.exec(*argv)
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._drain_stderr, daemon=True).start()

    def _drain_stderr(self) -> None:
        try:
            path = RUNS_DIR / self.id / "session" / "driver.stderr.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a") as handle:
                for chunk in self.proc.stderr:
                    line = chunk if isinstance(chunk, str) else chunk.decode("utf-8", "replace")
                    handle.write(line if line.endswith("\n") else line + "\n")
        except Exception:
            pass

    def _read_stdout(self) -> None:
        """Chunk-buffered JSONL reader: stdout may deliver partial or merged lines."""
        buffer = ""
        try:
            for chunk in self.proc.stdout:
                buffer += chunk if isinstance(chunk, str) else chunk.decode("utf-8", "replace")
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    if line.strip():
                        self.records.put(line)
        except Exception:
            pass
        if buffer.strip():
            self.records.put(buffer)
        self.records.put(None)

    # ---- control --------------------------------------------------------

    def proc_running(self) -> bool:
        try:
            return bool(self.proc) and self.proc.poll() is None
        except Exception:
            return False

    def send(self, command: dict) -> bool:
        self._log_rpc(json.dumps({"t": iso_now(), "dir": "cmd", **command},
                                 separators=(",", ":")))
        try:
            self.proc.stdin.write(json.dumps(command).encode() + b"\n")
            self.proc.stdin.drain()
            return True
        except Exception as error:
            self.log(f"[{self.id}] stdin write failed: {error}")
            return False

    def _log_rpc(self, line: str) -> None:
        try:
            path = RUNS_DIR / self.id / "session" / "rpc.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a") as handle:
                handle.write(line if line.endswith("\n") else line + "\n")
        except Exception:
            pass

    def save_session(self, dest: Path) -> bool:
        """Copy the Pi session JSONL out of the sandbox into Volume zslab."""
        if self.sandbox is None:
            return False
        try:
            process = self.sandbox.exec(
                "sh", "-c",
                'cd /root/.pi/agent/sessions 2>/dev/null && for f in */*.jsonl *.jsonl;'
                ' do [ -f "$f" ] && echo "@@@FILE:$f" && cat "$f"; done')
            data = process.stdout.read()
            if isinstance(data, bytes):
                data = data.decode("utf-8", "replace")
        except Exception as error:
            self.log(f"[{self.id}] session copy failed: {error}")
            return False
        dest.mkdir(parents=True, exist_ok=True)
        name, buffer = None, []
        try:
            for line in str(data).splitlines(keepends=True):
                if line.startswith("@@@FILE:"):
                    if name:
                        (dest / Path(name).name).write_text("".join(buffer))
                    name, buffer = line.strip()[len("@@@FILE:"):], []
                else:
                    buffer.append(line)
            if name:
                (dest / Path(name).name).write_text("".join(buffer))
        except Exception as error:
            self.log(f"[{self.id}] session write failed: {error}")
            return False
        return bool(name)

    def kill(self, reason: str) -> None:
        if self.state == "stopped":
            return
        self.stop_reason = reason
        if self.proc_running():
            self.send({"cmd": "shutdown"})
            deadline = time.time() + SHUTDOWN_GRACE_SECONDS
            while self.proc_running() and time.time() < deadline:
                time.sleep(1)
        if self.sandbox is not None:
            try:
                self.sandbox.terminate(wait=True)
            except Exception:
                pass
        self.state = "stopped"
