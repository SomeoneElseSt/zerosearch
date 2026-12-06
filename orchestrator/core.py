"""Orchestrator core: agent sandbox plumbing + shared orchestrator infrastructure.

Runs inside the deployed Modal function. One thread per agent supervises a Pi
sandbox through the bidirectional driver protocol (orchestrator/driver.py).

The only orchestrator mode is director (orchestrator/director.py): a main Pi
agent directs a population of sub-agents. This module keeps the parts every
mode needs: the Agent sandbox client, hub events, lease/handoff, persistence
and the per-agent supervision loop.
"""

import json
import queue
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path

import modal

REPO_DIR = Path("/opt/zs_repo")
SANDBOX_DIR = REPO_DIR / "sandbox"
ORCH_DIR = REPO_DIR / "orchestrator"
SKILLS_DIR = REPO_DIR / "skills"

sys.path.insert(0, str(SANDBOX_DIR))
import pi_sandbox  # noqa: E402

import resume  # noqa: E402
from hub_client import Hub  # noqa: E402

AGENT_IMAGE_DIR = "/opt/pi"
ZS_PATH = "/usr/local/bin/zs"
ZS_CONFIG_PATH = "/etc/zs.json"
AGENT_DIR = "/root/.pi/agent"
RUNS_DIR = Path("/runs")
DATA_VOLUME = "cityzero-sf"
RUNS_VOLUME = "zerosearch-runs"
TOKEN_SECRET = "zerosearch-token"

IDLE_NUDGE_SECONDS = 5 * 60
IDLE_KILL_SECONDS = 10 * 60
TURN_SOFT_CAP_SECONDS = 45 * 60
PROGRESS_SECONDS = 4 * 60
MAX_NUDGES = 2
KILLSWITCH_POLL_SECONDS = 30
HANDOFF_WAIT_SECONDS = 90  # 2 lease-poll cycles + yield drain margin
YIELD_DRAIN_SECONDS = 15
MAIN_STEER_TARGETS = {"main", "orchestrator", "coordinator", "director"}
SANDBOX_TIMEOUT_SECONDS = 12 * 3600
# The runs volume is mounted in the orchestrator: commit it often, off the loop.
COMMIT_INTERVAL_SECONDS = 30
# Bounded queue of problem lines waiting for the hub (drop oldest on overflow).
LOG_QUEUE_MAX = 200
LOG_WORKER_POLL_SECONDS = 1.0
PROBLEM_MARKERS = ("skipped", "failed", "error", "traceback", "exception",
                   "timeout", "unreachable")


def iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def is_problem_line(message: str) -> bool:
    """A log line that signals something went wrong (and so must outlive the
    container): skipped / failed / error / Traceback / exception / timeout /
    unreachable, case-insensitive."""
    lowered = str(message).lower()
    return any(marker in lowered for marker in PROBLEM_MARKERS)


def per_process_log_path(launch_id: str, started_at: float) -> Path:
    """One log file per orchestrator process: a resume starts a new container
    while the old one is still yielding, and both appending to one file loses
    lines (volume commits are whole-file last-writer-wins)."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(started_at))
    return RUNS_DIR / launch_id / "logs" / f"orchestrator-{stamp}.log"


class HubLogForwarder:
    """Non-blocking bridge from log() to hub `orch_log` events.

    submit() never blocks and never raises: lines go into a bounded queue read
    by a daemon sender thread, overflow drops the oldest line, and a failing
    hub is swallowed.
    """

    def __init__(self, hub, process_start: str, maxsize: int = LOG_QUEUE_MAX):
        self.hub = hub
        self.process_start = process_start
        self.queue: queue.Queue = queue.Queue(maxsize=maxsize)
        self.dropped = 0
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def submit(self, text: str) -> None:
        try:
            if self._stop.is_set():
                return
            self._ensure_worker()
            self.queue.put_nowait(text)
        except queue.Full:
            self.dropped += 1
            try:
                self.queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.queue.put_nowait(text)
            except queue.Full:
                pass
        except Exception:
            pass

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._thread is not None:
                return
            self._thread = threading.Thread(target=self._send_loop, daemon=True)
            self._thread.start()

    def _send_loop(self) -> None:
        while True:
            try:
                text = self.queue.get(timeout=LOG_WORKER_POLL_SECONDS)
            except queue.Empty:
                if self._stop.is_set():
                    return
                continue
            try:
                self.hub.event("orch_log", payload={
                    "text": text, "process_start": self.process_start})
            except Exception:
                pass

    def stop(self, timeout: float = 5.0) -> None:
        """Send what is queued, then let the sender thread finish."""
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout)


class Agent:
    """One Pi agent in a Modal Sandbox, driven through orchestrator/driver.py."""

    def __init__(self, agent_id: str, prompt: str, direction: dict,
                 skills: list[str], parent_id: str | None, hub: Hub,
                 model_id: str, hub_url: str, gateway_url: str, log,
                 max_seconds: int, launch_id: str = ""):
        self.id = agent_id
        self.prompt = prompt
        self.direction = direction
        self.skills = skills
        self.parent_id = parent_id
        self.hub = hub
        self.model_id = model_id
        self.hub_url = hub_url
        self.gateway_url = gateway_url
        self.log = log
        self.max_seconds = max_seconds
        self.launch_id = launch_id

        self.sandbox: modal.Sandbox | None = None
        self.sandbox_id = ""
        self.session_id = ""
        self.started_at = time.time()
        self.proc = None
        self.records: queue.Queue = queue.Queue()
        self.last_record_t = time.time()
        self.last_wd_check = 0.0
        self.last_progress_t = 0.0
        self.turn_started_t = time.time()
        self.wrap_nudged = False
        self.turns = 0
        self.nudges = 0
        self.last_running_at = 0.0
        self.state = "starting"  # starting|running|paused|done|stopped|killed|error
        self.stop_reason = ""
        self.last_activity = ""
        self.exit_code: int | None = None

    @property
    def state(self) -> str:
        return self._state

    @state.setter
    def state(self, state: str) -> None:
        if state == "running" or getattr(self, "_state", "") == "running":
            self.last_running_at = time.time()
        self._state = state

    # ---- lifecycle -----------------------------------------------------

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
        app = modal.App.lookup(pi_sandbox.APP_NAME, create_if_missing=True)
        secrets = [modal.Secret.from_name(pi_sandbox.PROXY_SECRET_NAME)]
        for optional in (TOKEN_SECRET, "subq-api", "perplexity-api"):
            try:
                secrets.append(modal.Secret.from_name(optional))
            except Exception:
                self.log(f"[{self.id}] secret {optional} missing")
        volumes = {
            "/runs": modal.Volume.from_name(RUNS_VOLUME),
        }
        try:
            volumes["/data"] = modal.Volume.from_name(DATA_VOLUME).read_only()
        except Exception:
            self.log(f"[{self.id}] {DATA_VOLUME} mount skipped")
        image = pi_sandbox.build_image()
        self.sandbox = modal.Sandbox.create(
            app=app, image=image, timeout=SANDBOX_TIMEOUT_SECONDS,
            cpu=pi_sandbox.SANDBOX_CPU, memory=pi_sandbox.SANDBOX_MEMORY_MIB,
            secrets=secrets, volumes=volumes,
            name=self.id, tags={"zs-agent": self.id, "zs-launch": self.launch_id},
        )
        self.sandbox_id = self.sandbox.object_id
        for path, content in pi_sandbox.pi_config_files(self.model_id).items():
            if path.endswith("settings.json"):
                settings = json.loads(content)
                # Shared endpoints 429 under concurrency — make Pi retry through it.
                settings["retry"] = {
                    "enabled": True, "maxRetries": 8, "baseDelayMs": 3000,
                    "maxAgentDelayMs": 120000,
                    "provider": {"maxRetries": 6, "maxRetryDelayMs": 120000,
                                 "timeoutMs": 120000},
                }
                if self.model_id.startswith("subq-"):
                    settings["defaultProvider"] = "subq"
                content = json.dumps(settings, indent=2)
            self.sandbox.filesystem.write_text(content, path)
            try:
                local = RUNS_DIR / self.id / "session" / "config" / Path(path).name
                local.parent.mkdir(parents=True, exist_ok=True)
                local.write_text(content)
            except Exception:
                pass

    def _install_tooling(self) -> None:
        fs = self.sandbox.filesystem
        fs.copy_from_local(str(ORCH_DIR / "driver.py"), f"{AGENT_IMAGE_DIR}/driver.py")
        fs.copy_from_local(str(ORCH_DIR / "zs"), ZS_PATH)
        for name in self.skills:
            skill_dir = SKILLS_DIR / name
            if not skill_dir.is_dir():
                continue
            for local_file in skill_dir.rglob("*"):
                if local_file.is_file():
                    remote = f"{AGENT_DIR}/skills/{name}/{local_file.relative_to(skill_dir).as_posix()}"
                    fs.make_directory(remote.rsplit("/", 1)[0])
                    fs.copy_from_local(str(local_file), remote)
        config = {
            "ZS_HUB_URL": self.hub_url, "ZS_GATEWAY_URL": self.gateway_url,
            "ZS_AGENT_ID": self.id, "ZS_PARENT_ID": self.parent_id or "",
        }
        fs.write_text(json.dumps(config), ZS_CONFIG_PATH)
        proc = self.sandbox.exec("chmod", "+x", ZS_PATH)
        proc.wait()

    def _launch_driver(self, session: str = "") -> None:
        argv = ["python3", f"{AGENT_IMAGE_DIR}/driver.py",
                "--max-seconds", str(self.max_seconds),
                "--model-name", self.model_id]
        if session:
            argv += ["--session", session]
        self.proc = self.sandbox.exec(*argv)
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._drain_stderr, daemon=True).start()

    def adopt(self, session_path: str = "", resume_prompt: bool = True) -> bool:
        """Re-attach a live sandbox after an orchestrator restart: verify identity,
        clear stale procs, refresh tooling, relaunch the driver on the saved session.
        resume_prompt=False adopts without prompting (e.g. a paused agent)."""
        try:
            self.sandbox = modal.Sandbox.from_id(self.sandbox_id)
            _, out, _ = pi_sandbox.run(self.sandbox, "cat /etc/zs.json 2>/dev/null || true")
            try:
                cfg = json.loads(out or "{}")
            except json.JSONDecodeError:
                cfg = {}
            if cfg.get("ZS_AGENT_ID") and cfg["ZS_AGENT_ID"] != self.id:
                raise RuntimeError(
                    f"sandbox {self.sandbox_id} belongs to {cfg['ZS_AGENT_ID']}")
            # Rebase the budget clock BEFORE killing the stale driver: its argv
            # --max-seconds counts from its own launch — subtract its age, not
            # the agent's lifetime (double-subtracting shrinks it to the floor).
            _, drv, _ = pi_sandbox.run(self.sandbox, resume.DRIVER_PROBE)
            m = resume.DRIVER_PROBE_RE.search(drv or "")
            if m:
                self.max_seconds = max(120, int(m.group(2)) - int(m.group(1)))
            pi_sandbox.run(self.sandbox, resume.KILL_STALE)
            fs = self.sandbox.filesystem
            fs.copy_from_local(str(ORCH_DIR / "driver.py"), f"{AGENT_IMAGE_DIR}/driver.py")
            fs.copy_from_local(str(ORCH_DIR / "zs"), ZS_PATH)
            self.sandbox.exec("chmod", "+x", ZS_PATH).wait()
            session = session_path or self.session_id or ""
            if not session:
                _, sess_out, _ = pi_sandbox.run(self.sandbox, resume.SESSIONS_LS)
                session = (sess_out or "").strip()
            self.max_seconds = max(120, int(self.max_seconds))
            self._launch_driver(session=session)
        except Exception as error:
            self.state = "error"
            self.stop_reason = f"adopt failed: {error}"
            self.log(f"[{self.id}] adopt failed: {error}")
            return False
        self.state = "running"
        self.log(f"[{self.id}] adopted sandbox={self.sandbox_id} "
                 f"session={'yes' if session else 'fresh'} remaining={self.max_seconds}s")
        if resume_prompt:
            self.send({"cmd": "prompt", "message": resume.RESUME_PROMPT})
        return True

    def _drain_stderr(self) -> None:
        try:
            path = RUNS_DIR / self.id / "session" / "driver.stderr.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a") as fh:
                for chunk in self.proc.stderr:
                    line = chunk if isinstance(chunk, str) else chunk.decode("utf-8", "replace")
                    fh.write(line if line.endswith("\n") else line + "\n")
        except Exception:
            pass

    def _read_stdout(self) -> None:
        """Chunk-buffered JSONL reader: stdout may deliver partial or merged lines."""
        buffer = ""
        try:
            for chunk in self.proc.stdout:
                self.last_record_t = time.time()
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

    # ---- control -------------------------------------------------------

    def saved_session(self) -> str:
        """The Pi session to resume: known id, else the newest session file in the sandbox."""
        if self.session_id:
            return self.session_id
        if not self.sandbox:
            return ""
        try:
            _, out, _ = pi_sandbox.run(self.sandbox, resume.SESSIONS_LS)
            return (out or "").strip()
        except Exception as error:
            self.log(f"[{self.id}] session lookup failed: {error}")
            return ""

    def relaunch(self, session: str = "") -> bool:
        """Start a fresh driver process in the SAME sandbox (Pi exits when a turn
        ends, so a paused sandbox can hold no live process)."""
        if not self.sandbox:
            return False
        try:
            self._launch_driver(session=session)
        except Exception as error:
            self.log(f"[{self.id}] driver relaunch failed: {error}")
            return False
        self.log(f"[{self.id}] driver relaunched session={'yes' if session else 'fresh'}")
        return True

    def proc_running(self) -> bool:
        """poll() on a dead sandbox raises NotFoundError — treat as exited.
        Never let it crash a supervise thread (zombie-state wedge, 04:21Z)."""
        try:
            return bool(self.proc) and self.proc.poll() is None
        except Exception:
            return False

    def send(self, command: dict) -> bool:
        self._log_rpc(json.dumps(
            {"t": iso_now(), "dir": "cmd", **command}, separators=(",", ":")))
        try:
            self.proc.stdin.write(json.dumps(command).encode() + b"\n")
            self.proc.stdin.drain()
            return True
        except Exception as error:
            self.log(f"[{self.id}] stdin write failed: {error}")
            return False

    def _log_rpc(self, line: str) -> None:
        """Append one line to the agent's rpc.jsonl on the runs volume."""
        try:
            path = RUNS_DIR / self.id / "session" / "rpc.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a") as fh:
                fh.write(line if line.endswith("\n") else line + "\n")
        except Exception:
            pass

    def kill(self, reason: str) -> None:
        self.state = "killed"
        self.stop_reason = reason
        try:
            self.send({"cmd": "shutdown"})
            deadline = time.time() + 15
            while self.proc_running() and time.time() < deadline:
                time.sleep(1)
        except Exception:
            pass
        if self.sandbox:
            try:
                self.sandbox.terminate(wait=True)
            except Exception:
                pass


class Orchestrator:
    """Shared orchestrator state: hub, lease, persistence, supervision."""

    def __init__(self, config: dict):
        self.resume_id = config.get("resume_launch_id") or ""
        self._explicit = config.get("_explicit") or {}
        self.population_size = config.get("population") or 2
        # Model pool: spread agents across shared endpoints.
        self.model_ids = config.get("model_ids") or (
            [config["model_id"]] if config.get("model_id") else [])
        # No enforcement any more (spend caps removed); kept for hub display
        # and so old launch records / commands keep working.
        self.budget_cap = float(config.get("budget_cap") or 30.0)
        self.global_budget_cap = float(config.get("global_budget_cap") or 150.0)
        self.hub_url = config.get("hub_url", "")
        self.gateway_url = config.get("gateway_url", "")
        self.agent_max_seconds = int(config.get("agent_max_seconds") or 6 * 3600)
        self.deadline = float(config.get("deadline_epoch") or 0.0)
        self.started_at = time.time()
        self._proc_started_at = self.started_at
        self.launch_id = config.get("launch_id") or uuid.uuid4().hex
        self.dry_run = bool(config.get("dry_run", False))
        self._local_resume = bool(config.get("_local_resume"))
        self._superseded = False
        self.lease_token = ""
        self._state_dict = None
        self._resume_live: list[dict] = []
        self._resume_terminal: list[dict] = []
        self._steer_seen: set = set()
        self._steer_init = False
        self._attention_seen: dict[str, float] = {}
        self._main_steer: list[str] = []          # operator notes for the main agent
        self._prev_lease_token = ""

        self.hub = Hub(self.hub_url, __import__("os").environ.get("ZEROSEARCH_TOKEN", ""))
        self.agents: dict[str, Agent] = {}
        self.seq = 0
        self.problem = (REPO_DIR / "PROBLEM.md").read_text() if (REPO_DIR / "PROBLEM.md").exists() else ""
        self.log_path = None if self._local_resume else self._resolve_log_path(config)
        self.process_start = iso_now()
        self.log_forwarder = HubLogForwarder(self.hub, self.process_start)
        self._commit_stop: threading.Event | None = None
        self._commit_thread: threading.Thread | None = None
        if not self._local_resume:
            self._tee_stdio()

    def _resolve_log_path(self, config: dict) -> Path:
        """Per-process log under /runs/<launch>/logs/; the legacy
        orchestrator.log path only as a fallback where /runs is unavailable."""
        path = per_process_log_path(self.launch_id, self.started_at)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            return path
        except OSError:
            return Path(config.get("log_path") or "/tmp/orchestrator.log")

    def _tee_stdio(self) -> None:
        """Mirror container stdout/stderr to /runs/<launch>/container_stdout.log —
        modal app logs are the only other copy and they die with the app."""
        try:
            path = RUNS_DIR / self.launch_id / "container_stdout.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(path, "a", buffering=1)
        except Exception:
            return

        class _Tee:
            def __init__(self, orig):
                self.orig = orig

            def write(self, s):
                try:
                    fh.write(s)
                except Exception:
                    pass
                return self.orig.write(s)

            def flush(self):
                try:
                    fh.flush()
                except Exception:
                    pass
                return self.orig.flush()

        sys.stdout = _Tee(sys.stdout)
        sys.stderr = _Tee(sys.stderr)

    def log(self, message: str) -> None:
        line = f"{iso_now()} {message}"
        try:
            print(line, flush=True)
        except Exception:
            pass
        if self._local_resume:
            return
        try:
            with open(self.log_path, "a") as fh:
                fh.write(line + "\n")
        except Exception:
            pass
        if is_problem_line(message):
            self.log_forwarder.submit(line)

    def _guarded(self, name: str, target):
        """Wrap a background-thread body: an uncaught exception is logged with
        its traceback instead of vanishing with the thread."""
        def guarded() -> None:
            try:
                target()
            except Exception:
                self.log(f"{name} thread crashed:\n{traceback.format_exc()}")
        return guarded

    # ---- attention events (things only a human can fix) -------------------

    def _attention(self, source: str, severity: str, message: str, fix: str) -> None:
        """Deduped `attention` hub event: same source+message <=1 per 30 min."""
        seen = self._attention_seen
        key = f"{source}|{message[:120]}"
        if time.time() - seen.get(key, 0) < 30 * 60:
            return
        seen[key] = time.time()
        self.log(f"ATTENTION [{severity}] {source}: {message[:200]}")
        self.hub.event("attention", payload={
            "source": source, "severity": severity,
            "message": message[:500], "fix": fix})

    # ---- spawning -------------------------------------------------------

    def new_agent_id(self) -> str:
        self.seq += 1
        return f"{self.launch_id}-w{self.seq:03d}"

    # ---- per-agent supervision ------------------------------------------

    def _on_settled(self, agent: Agent, record: dict) -> None:
        raise NotImplementedError

    def supervise(self, agent: Agent) -> None:
        """Consume one agent's record stream until it ends. Runs in a thread."""
        while agent.state == "running":
            try:
                line = agent.records.get(timeout=30)
            except queue.Empty:
                line = "timeout"
            if line is None:
                break
            if line == "timeout":
                self._check_watchdog(agent)
                continue
            self._rpc_log(agent, line)
            try:
                record = json.loads(line)
            except (json.JSONDecodeError, TypeError):
                continue
            self._handle_record(agent, record)
            if agent.state != "running":
                break
            # Watchdog is time-based too: a busy agent streams records constantly
            # and would never hit the queue-timeout tick above.
            if time.time() - agent.last_wd_check > 30:
                agent.last_wd_check = time.time()
                self._check_watchdog(agent)
                if agent.state != "running":
                    break
        if agent.state == "running":
            agent.state = "done"
            try:
                agent.exit_code = agent.proc.poll() if agent.proc else None
            except Exception:
                agent.exit_code = None
        self._retire(agent)

    def _handle_record(self, agent: Agent, record: dict) -> None:
        driver_event = record.get("driver")
        if driver_event == "ready":
            agent.session_id = str(record.get("session_id") or "")
            self._persist_agents()
            return
        if driver_event == "settled":
            self._on_settled(agent, record)
            return
        if driver_event == "provider_switch":
            self.log(f"[{agent.id}] provider switch -> {record.get('to')} "
                     f"(turn {record.get('turn')}): {str(record.get('reason'))[:120]}")
            self.hub.event("provider_switch", agent_id=agent.id, payload={
                "from": record.get("from"), "to": record.get("to"),
                "reason": record.get("reason"), "turn": record.get("turn"),
            })
            return
        if driver_event == "error":
            self.log(f"[{agent.id}] driver error: {record.get('message')}")
            if agent.nudges < MAX_NUDGES:
                agent.nudges += 1
                agent.send({"cmd": "prompt",
                            "message": "The previous turn ended in an error. Reassess and continue, or stop cleanly."})
            else:
                self._kill_agent(agent, "driver error")
            return
        kind = record.get("type")
        if kind == "tool_call":
            agent.last_activity = str(record.get("tool") or record.get("name") or "")[:200]
        elif kind == "tool_result":
            agent.last_activity = str(record.get("result", ""))[:200]

    def _check_watchdog(self, agent: Agent) -> None:
        silent = time.time() - agent.last_record_t
        turn_age = time.time() - agent.turn_started_t
        if time.time() - agent.last_progress_t > PROGRESS_SECONDS:
            agent.last_progress_t = time.time()
            self._commit_runs()
            self.hub.event("progress", agent_id=agent.id, payload={
                "turn": agent.turns, "turn_age_s": int(turn_age),
                "silent_s": int(silent), "nudges": agent.nudges,
                "activity": agent.last_activity[:300]})
        if turn_age > TURN_SOFT_CAP_SECONDS and not agent.wrap_nudged:
            agent.wrap_nudged = True
            self.log(f"[{agent.id}] turn running {int(turn_age)}s — wrap-up steer")
            agent.send({"cmd": "steer", "message":
                        "You've been on this turn a long time. Wrap up the current step "
                        "now: report what you did and found in a few lines, post any finding "
                        "to the archive, then end your turn."})
        if agent.proc and not agent.proc_running():
            agent.state = "done"
            return
        if silent > IDLE_KILL_SECONDS or agent.nudges >= MAX_NUDGES and silent > IDLE_NUDGE_SECONDS:
            self._kill_agent(agent, f"idle {int(silent)}s after {agent.nudges} nudges")
            return
        if silent > IDLE_NUDGE_SECONDS:
            agent.nudges += 1
            self.log(f"[{agent.id}] idle {int(silent)}s — nudge {agent.nudges}")
            self.hub.event("nudge", agent_id=agent.id,
                           payload={"silent_s": int(silent), "nudge": agent.nudges})
            agent.send({"cmd": "steer", "message":
                        "Watchdog: no output for a while. Report status in one line, then "
                        "continue. If a command is hung, stop it and move on."})

    def _steer_targets(self, target: str) -> list:
        running = [a for a in self.agents.values() if a.state == "running"]
        if target == "all":
            return running
        return [a for a in running if a.id == target]

    def _poll_operator_steer(self) -> None:
        """Forward operator_steer hub events to agents as steer commands;
        target=main queues the message onto the next main-agent prompt."""
        try:
            events = self.hub.events(kind="operator_steer", limit=0)
        except Exception:
            return
        keys = [(e.get("t"), json.dumps(e.get("payload"), sort_keys=True))
                for e in events]
        if not self._steer_init:
            self._steer_init = True
            self._steer_seen.update(keys)
            return
        for e, key in zip(events, keys):
            if key in self._steer_seen:
                continue
            self._steer_seen.add(key)
            p = e.get("payload") or {}
            message = str(p.get("message") or "").strip()
            if not message:
                continue
            target = str(p.get("target") or p.get("agent_id") or "")
            if target.strip().lower() in MAIN_STEER_TARGETS:
                self._main_steer.append(message)
                self.log(f"operator steer -> main agent (next prompt): {message[:120]}")
                self.hub.event("nudge", agent_id="orchestrator", payload={
                    "operator": True, "target": "main", "message": message[:300]})
                continue
            targets = self._steer_targets(target)
            self.log(f"operator_steer target={target or '?'}: "
                     f"{len(targets)} agent(s) — {message[:120]}")
            for agent in targets:
                agent.send({"cmd": "steer", "message": f"[Operator] {message}"})
                self.hub.event("nudge", agent_id=agent.id,
                               payload={"operator": True, "message": message[:300]})

    def _kill_agent(self, agent: Agent, reason: str) -> None:
        if self._superseded or self._lease_lost():
            return  # lease moved — the new owner decides this agent's fate
        self.log(f"[{agent.id}] killing: {reason}")
        agent.kill(reason)
        self.hub.event("agent_killed", agent_id=agent.id, payload={"reason": reason})

    def _retire(self, agent: Agent) -> None:
        if self._superseded or self._lease_lost():
            return  # lease moved — new orchestrator owns the sandbox; never
                    # terminate, never post agent_finished (it isn't finished)
        self._persist_session(agent)
        self._persist_sandbox_fs(agent)
        if agent.sandbox:
            try:
                agent.sandbox.terminate(wait=True)
            except Exception:
                pass
        self.hub.event("agent_finished", agent_id=agent.id, payload={
            "state": agent.state, "reason": agent.stop_reason,
            "turns": agent.turns, "exit_code": agent.exit_code,
        })
        self.log(f"[{agent.id}] finished state={agent.state} turns={agent.turns} "
                 f"reason={agent.stop_reason[:120]}")
        self._persist_agents()

    def _persist_agents(self) -> None:
        resume.save_snapshot(self)

    def _append_transcript(self, agent: Agent, entry: dict) -> None:
        path = RUNS_DIR / agent.id / "orchestrator-log.jsonl"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a") as fh:
                fh.write(json.dumps(entry) + "\n")
        except Exception:
            pass

    def _rpc_log(self, agent: Agent, line: str) -> None:
        """Every raw driver record (the full Pi RPC stream) persisted per agent."""
        agent._log_rpc(line)

    def _persist_session(self, agent: Agent) -> None:
        """Copy the Pi session JSONL out of the sandbox before it dies."""
        if not agent.sandbox:
            return
        try:
            proc = agent.sandbox.exec(
                "sh", "-c",
                'cd /root/.pi/agent/sessions 2>/dev/null && for f in */*.jsonl *.jsonl;'
                ' do [ -f "$f" ] && echo "@@@FILE:$f" && cat "$f"; done')
            data = proc.stdout.read()
            if isinstance(data, bytes):
                data = data.decode("utf-8", "replace")
        except Exception as error:
            self.log(f"[{agent.id}] session copy failed: {error}")
            return
        dest = RUNS_DIR / agent.id / "session"
        name, buf = None, []
        try:
            dest.mkdir(parents=True, exist_ok=True)
            for line in str(data).splitlines(keepends=True):
                if line.startswith("@@@FILE:"):
                    if name:
                        (dest / Path(name).name).write_text("".join(buf))
                    name, buf = line.strip()[len("@@@FILE:"):], []
                else:
                    buf.append(line)
            if name:
                (dest / Path(name).name).write_text("".join(buf))
            self.log(f"[{agent.id}] session copied to {dest}")
        except Exception as error:
            self.log(f"[{agent.id}] session write failed: {error}")
        self._commit_runs()

    def _persist_sandbox_fs(self, agent: Agent) -> None:
        """Tar the sandbox's internal filesystem onto /runs (mounted in the
        sandbox) before terminate — workspace files, configs, anything the
        agent wrote outside /runs."""
        if not agent.sandbox:
            return
        try:
            proc = agent.sandbox.exec(
                "sh", "-c",
                f"mkdir -p /runs/{agent.id}/session && "
                "tar czf /runs/" + agent.id + "/session/sandbox_fs.tar.gz -C / "
                "--exclude='root/.cache' --exclude='*/site-packages' "
                "--exclude='*/node_modules' --exclude='*/__pycache__' "
                "--exclude='*/dist-packages' --exclude='*/.npm' "
                "root home tmp etc 2>/dev/null; "
                "ls -la /runs/" + agent.id + "/session/sandbox_fs.tar.gz")
            out = proc.stdout.read()
            self.log(f"[{agent.id}] sandbox fs tarred: {str(out).strip()[:120]}")
        except Exception as error:
            self.log(f"[{agent.id}] sandbox fs tar failed: {error}")
        self._commit_runs()

    def _commit_runs(self, report: bool = False) -> None:
        try:
            modal.Volume.from_name(RUNS_VOLUME).commit()
        except Exception as error:
            if report:
                print(f"{iso_now()} runs volume commit failed: {error}", flush=True)

    def _start_commit_thread(self) -> None:
        """Commit the runs volume every ~30 s off the main loop."""
        if self._commit_thread is not None:
            return
        self._commit_stop = threading.Event()
        self._commit_thread = threading.Thread(target=self._commit_loop, daemon=True)
        self._commit_thread.start()

    def _commit_loop(self) -> None:
        while not self._commit_stop.wait(COMMIT_INTERVAL_SECONDS):
            self._commit_runs(report=True)

    def _shutdown_logs(self) -> None:
        """Stop the commit thread, flush queued problem lines, commit once."""
        if self._commit_stop is not None:
            self._commit_stop.set()
        if self._commit_thread is not None:
            self._commit_thread.join(timeout=5)
            self._commit_thread = None
        self.log_forwarder.stop()
        self._commit_runs(report=True)

    # ---- lease: single-owner handoff ---------------------------------------

    def _lease_key(self) -> str:
        return f"orchestrator_lease:{self.launch_id}"

    def _take_lease(self, state) -> bool:
        """Per-launch lease: write + read-back; only one holder proceeds.
        Also writes the legacy GLOBAL key when superseding a same-launch
        holder — old-version calls only watch the global key, so that's how
        a resume yields them. Never write global for a different launch."""
        self.lease_token = uuid.uuid4().hex
        try:
            prev = state.get(self._lease_key()) or {}
            prev_global = state.get("orchestrator_lease") or {}
            self._prev_lease_token = str(prev.get("token") or "")
            if not self._prev_lease_token and \
                    prev_global.get("launch_id") == self.launch_id:
                self._prev_lease_token = str(prev_global.get("token") or "")
            state[self._lease_key()] = {
                "token": self.lease_token, "launch_id": self.launch_id,
                "t": time.time()}
            if prev_global.get("launch_id") == self.launch_id:
                state["orchestrator_lease"] = {
                    "token": self.lease_token, "launch_id": self.launch_id,
                    "t": time.time()}
            time.sleep(0.5)
            back = state.get(self._lease_key())
            if back and back.get("token") != self.lease_token:
                self.log("lease race lost — another orchestrator owns this launch")
                return False
        except Exception as error:
            self.log(f"lease write failed ({error}) — proceeding anyway")
        self.hub.event("orchestrator_lease", payload={
            "launch_id": self.launch_id, "resume": bool(self.resume_id)})
        return True

    def _wait_for_handoff(self, state) -> None:
        """Phase 2 of the handoff: wait for the previous lease holder to ack
        (or time out) BEFORE touching any sandbox. Adopting under an
        un-yielded owner looks like a driver crash to it — its _retire races
        the adoption and terminates the sandboxes (learned the hard way:
        7 agents killed 2026-12-06T04:20Z)."""
        if not self._prev_lease_token:
            return
        self.log(f"handoff: waiting for prior holder to yield "
                 f"(<= {HANDOFF_WAIT_SECONDS}s)")
        deadline = time.time() + HANDOFF_WAIT_SECONDS
        while time.time() < deadline:
            try:
                ack = state.get(f"orchestrator_lease_ack:{self.launch_id}") or {}
            except Exception:
                ack = {}
            if ack.get("yielded_to") == self.lease_token:
                self.log(f"handoff: prior holder yielded — "
                         f"{ack.get('drained', '?')}/{ack.get('total', '?')} drivers drained")
                return
            time.sleep(2)
        self.log("handoff: no ack within timeout — prior holder likely dead; "
                 "adopting with stale-proc cleanup")

    def _yield_lease(self) -> None:
        """Lease lost: shut our drivers down gracefully, then ack so the new
        holder can adopt a quiet system. Drivers exit via the shutdown cmd
        (pi terminated by the driver itself) — sandboxes never touched."""
        self._superseded = True  # FIRST — supervise/retire check it before acting
        live = [a for a in self.agents.values() if a.proc_running()]
        for agent in live:
            try:
                agent.send({"cmd": "shutdown"})
            except Exception:
                pass
        deadline = time.time() + YIELD_DRAIN_SECONDS
        while time.time() < deadline and any(a.proc_running() for a in live):
            time.sleep(1)
        drained = sum(1 for a in live if not a.proc_running())
        try:
            lease = self._state_dict.get(self._lease_key()) or {}
            self._state_dict[f"orchestrator_lease_ack:{self.launch_id}"] = {
                "from": self.lease_token,
                "yielded_to": lease.get("token", ""),
                "drained": drained, "total": len(live), "t": time.time()}
        except Exception as error:
            self.log(f"lease ack write failed: {error}")
        self.log(f"yielded to new lease holder — {drained}/{len(live)} "
                 f"drivers drained; agents left running for adoption")
        self._commit_runs(report=True)

    def _lease_lost(self) -> bool:
        if self._state_dict is None or not self.lease_token:
            return False
        try:
            lease = self._state_dict.get(self._lease_key())
            global_lease = self._state_dict.get("orchestrator_lease")
        except Exception:
            return False
        if lease and lease.get("token") != self.lease_token:
            return True
        # An old-version call re-resuming this launch only writes the global key.
        return bool(global_lease) and \
            global_lease.get("launch_id") == self.launch_id and \
            global_lease.get("token") != self.lease_token

    def _log_adoption_plan(self) -> None:
        self.log(f"adoption plan for {len(self._resume_live)} live agents:")
        index = resume._sandbox_index()
        self.log(f"  {len(index)} live pi sandboxes discovered")
        for m in self._resume_live:
            entry = index.get(m.get("id")) or {}
            sid = m.get("sandbox_id") or entry.get("sandbox_id", "")
            cap = entry.get("driver_max_seconds") or m.get("max_seconds") or 0
            started = m.get("started_at") or time.time()
            remaining = max(0, int(cap - (time.time() - started)))
            self.log(f"  {m.get('id')}: state={m.get('state')} "
                     f"sandbox={sid or 'NOT FOUND'} remaining={remaining}s "
                     f"session={'yes' if entry.get('session_path') else '?'} "
                     f"dir={m.get('direction_id') or ''}")
