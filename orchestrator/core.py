"""Orchestrator core: per-agent sandbox supervision + the population loop.

Runs inside the deployed Modal function. One thread per agent supervises a Pi
sandbox through the bidirectional driver protocol (orchestrator/driver.py).
"""

import datetime
import json
import queue
import random
import re
import sys
import threading
import time
import uuid
from pathlib import Path

import modal
from modal.exception import InvalidError, NotFoundError

REPO_DIR = Path("/opt/zs_repo")
SANDBOX_DIR = REPO_DIR / "sandbox"
ORCH_DIR = REPO_DIR / "orchestrator"
SKILLS_DIR = REPO_DIR / "skills"

sys.path.insert(0, str(SANDBOX_DIR))
import pi_sandbox  # noqa: E402

import briefs  # noqa: E402
import ga  # noqa: E402
import llm  # noqa: E402
import resume  # noqa: E402
import seeds  # noqa: E402
import skills_gen  # noqa: E402
import supervisor  # noqa: E402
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
MAX_TURNS = 40
KILLSWITCH_POLL_SECONDS = 30
HANDOFF_WAIT_SECONDS = 90  # 2 lease-poll cycles + yield drain margin
YIELD_DRAIN_SECONDS = 15
SUBMIT_SOFT_FRAC = 0.5   # of agent lifetime: "build the submission now"
SUBMIT_HARD_FRAC = 0.8   # of agent lifetime: "submit best run, even rough"
SUBMIT_SOFT_MSG = ("Half your time is gone and you haven't submitted yet — build your "
                   "end-to-end submission now: pick your strongest experiment, get "
                   "out/cameras.json (>=30% registered) + splat + method.md + summary.md "
                   "through a gateway run, then `zs submit --exp-id <id>`.")
SUBMIT_HARD_MSG = ("Time is almost up — submit your best run now, even rough: "
                   "`zs submit --exp-id <your best>`. A rough candidate beats none; "
                   "an agent that never submits is not finished.")
MAIN_STEER_TARGETS = {"main", "orchestrator", "coordinator", "director"}
SANDBOX_TIMEOUT_SECONDS = 12 * 3600


def iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Agent:
    """One Pi agent in a Modal Sandbox, driven through orchestrator/driver.py."""

    def __init__(self, agent_id: str, island: int, generation: int,
                 prompt: str, direction: dict, skills: list[str],
                 parent_id: str | None, hub: Hub, model_id: str,
                 hub_url: str, gateway_url: str, log, max_seconds: int,
                 launch_id: str = ""):
        self.id = agent_id
        self.island = island
        self.generation = generation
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
        self.submit_soft_steered = False
        self.submit_hard_steered = False
        self.lifetime_seconds = max_seconds  # adopt() extends it to elapsed+remaining
        self.wrap_nudged = False
        self.turns = 0
        self.nudges = 0
        self.state = "starting"  # starting|running|paused|done|stopped|killed|error
        self.stop_reason = ""
        self.last_activity = ""
        self.exit_code: int | None = None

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
                skill_dir = skills_gen.generated_dir(name)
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
            elapsed = time.time() - self.started_at
            self.max_seconds = max(120, int(self.max_seconds))
            self.lifetime_seconds = int(elapsed) + self.max_seconds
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
    def __init__(self, config: dict):
        self.resume_id = config.get("resume_launch_id") or ""
        self._explicit = config.get("_explicit") or {}
        self.population_size = config.get("population") or 2
        self.n_islands = config.get("islands") or 2
        # Model pool: spread agents across shared endpoints — 429 limits are per
        # model per workspace. First entry is the goal-checker model.
        self.model_ids = config.get("model_ids") or (
            [config["model_id"]] if config.get("model_id") else [])
        self.checker_model_id = config.get("checker_model_id") or (
            self.model_ids[0] if self.model_ids else "")
        # Giga-brain for main agent selection only — never in the agents' rotation.
        self.orchestrator_model_id = config.get(
            "orchestrator_model_id") or self.checker_model_id
        self.global_budget_cap = float(config.get("global_budget_cap") or 150.0)
        self.hub_url = config.get("hub_url", "")
        self.gateway_url = config.get("gateway_url", "")
        self.budget_cap = float(config.get("budget_cap") or 30.0)
        self.agent_max_seconds = int(config.get("agent_max_seconds") or 6 * 3600)
        self.deadline = float(config.get("deadline_epoch") or ga.deadline_epoch())
        self.started_at = time.time()
        self.launch_id = config.get("launch_id") or uuid.uuid4().hex
        self.dry_run = bool(config.get("dry_run", False))
        self.preflight = bool(config.get("preflight", False))
        self._superseded = False
        self.lease_token = ""
        self._state_dict = None
        self._island_cycle = 0
        self._resume_live: list[dict] = []
        self._resume_terminal: list[dict] = []
        self._steer_seen: set = set()
        self._steer_init = False
        self._submitted: dict[str, list[str]] = {}  # agent_id -> exp_ids submitted
        self._main_steer: list[str] = []          # operator notes for the main agent
        self._prev_lease_token = ""

        self.hub = Hub(self.hub_url, __import__("os").environ.get("ZEROSEARCH_TOKEN", ""))
        self.rng = random.Random(config.get("seed", time.time()))
        self.plateau = ga.PlateauTracker()
        self.agents: dict[str, Agent] = {}
        self.used_directions: set[str] = set()
        self._attention_seen: dict[str, float] = {}
        self.spawn_fail_streak = 0
        self.seq = 0
        self.seed_ideas, self.seed_notes = seeds.load(ORCH_DIR / "SEED_IDEAS.md")
        self.seed_cursor: dict[int, int] = {}
        llm.set_log_path(str(RUNS_DIR / self.launch_id / "orchestrator_llm.jsonl"))
        self.problem = (REPO_DIR / "PROBLEM.md").read_text() if (REPO_DIR / "PROBLEM.md").exists() else ""
        self.log_path = Path(config.get("log_path", "/tmp/orchestrator.log"))
        self._tee_stdio()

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
        print(line, flush=True)
        try:
            with open(self.log_path, "a") as fh:
                fh.write(line + "\n")
        except Exception:
            pass

    # ---- attention events (things only Steve can fix) --------------------

    def _attention(self, source: str, severity: str, message: str, fix: str) -> None:
        """Deduped `attention` hub event: same source+message <=1 per 30 min."""
        key = f"{source}|{message[:120]}"
        if time.time() - self._attention_seen.get(key, 0) < 30 * 60:
            return
        self._attention_seen[key] = time.time()
        self.log(f"ATTENTION [{severity}] {source}: {message[:200]}")
        self.hub.event("attention", payload={
            "source": source, "severity": severity,
            "message": message[:500], "fix": fix})

    def _dispatch_verification(self) -> None:
        status, response = self.hub._request("/verification/claim", "POST", {"launch_id": self.launch_id})
        job = response.get("job") if status == 200 else None
        if not job:
            return
        exp = job["exp_id"]
        update = {"attempt": job["attempts"]}
        verifier = modal.Function.from_name("zerosearch-verifier", "verify")
        try:
            verifier.hydrate()
        except Exception as error:
            update["retryable"] = True
            self.log(f"verification lookup for {exp} failed: {type(error).__name__}")
            self.hub._request(f"/verification/{exp}", "POST", update)
            return
        try:
            call = verifier.spawn(job["agent_id"], exp)
            update["call_id"] = call.object_id
            self.log(f"queued verification for {exp}: {call.object_id}")
        except Exception as error:
            # A lost response can mean Modal accepted the input. Only retry
            # rejections that establish the dispatch never happened.
            update["retryable"] = isinstance(error, (InvalidError, NotFoundError))
            self.log(f"verification dispatch attempt {job['attempts']} for {exp} failed: {type(error).__name__}")
        self.hub._request(f"/verification/{exp}", "POST", update)

    # ---- spawning -------------------------------------------------------

    def new_agent_id(self, island: int, generation: int) -> str:
        self.seq += 1
        return f"{self.launch_id}-a{island}-g{generation}-{self.seq:03d}"

    def compose_spawn(self, island: int) -> dict:
        """Decide the next agent's genetics: explore direction vs exploit parent."""
        leaderboard = [c for c in ([] if self.dry_run else self.hub.leaderboard())
                       if self._research_entry(c.get("agent_id"), c.get("exp_id") or c.get("id"))]
        plateaued = self.plateau.update(leaderboard)
        explore_p = ga.annealed_explore(time.time(), self.started_at, self.deadline)
        # Exploit can start before the first verdict: submissions, finished
        # experiments and findings are pickable evidence too.
        exploring = self.preflight or self.rng.random() < explore_p \
            or not (leaderboard or self._has_evidence())

        parent = None
        crossover = None
        generation = 0
        if exploring:
            direction = briefs.pick_direction(self.rng, self.used_directions)
            seed = None if self.preflight else seeds.next_idea(
                self.seed_ideas, island, self.seed_cursor)
            if seed:
                direction = {**direction, "id": f"{direction['id']}+seed"}
                direction["brief"] += (
                    "\n\nYour starting hypothesis for generation 0 (test it "
                    "honestly; abandon it if the evidence says so):\n- " + seed)
        else:
            parent = self._select_parent(leaderboard, island)
            if parent is None:
                direction = briefs.pick_direction(self.rng, self.used_directions)
                exploring = True
            else:
                parent_id = parent.get("agent_id", "unknown")
                parent_exp = parent.get("exp_id") or parent.get("id")
                method = self._read_method(parent_id, parent_exp)
                direction = {
                    "id": f"exploit-{parent_exp}",
                    "title": f"Improve on {parent_id}/{parent_exp} (rating {ga.rating(parent):.2f})",
                    "brief": (
                        "A parent lineage was picked as promising. Extend its mechanism; "
                        "do not re-run it unchanged. Parent method.md follows:\n\n" + method[:8000]
                    ),
                }
                generation = self._generation_of(parent_id) + 1
                second = ga.pick_second_parent(leaderboard, parent, island, self.rng)
                if second and self.rng.random() < 0.4:
                    crossover = {
                        "parent_a": f"{parent.get('agent_id')}/{parent_exp}",
                        "method_a": method[:3000],
                        "parent_b": f"{second.get('agent_id')}/{second.get('exp_id') or second.get('id')}",
                        "method_b": self._read_method(
                            second.get("agent_id", ""), second.get("exp_id") or second.get("id"))[:3000],
                    }
        skills = ga.pick_skills(self.rng, plateaued,
                                generated=skills_gen.generated_names())
        agent_id = self.new_agent_id(island, generation)
        model_id = self.model_ids[self.seq % len(self.model_ids)]
        prompt = briefs.format_prompt(
            agent_id=agent_id, island=island, generation=generation,
            direction=direction, skills=skills, problem=self.problem,
            deadline=datetime.datetime.fromtimestamp(self.deadline, datetime.timezone.utc).isoformat(),
            budget_cap=self.budget_cap,
            crossover=crossover,
        )
        if self.preflight:
            prompt += ("\nThis launch lasts only 20 minutes. Run a proven fast pipeline on one dev tile "
                       "first. Submit your best eligible candidate promptly after measuring coverage. "
                       "Use a single L4 and release it between iterations.\n")
        self.used_directions.add(direction["id"])
        return {
            "agent_id": agent_id, "island": island, "generation": generation,
            "direction": direction, "skills": skills, "prompt": prompt,
            "parent_id": (parent or {}).get("agent_id") if parent else None,
            "plateaued": plateaued, "exploring": exploring, "model_id": model_id,
        }

    @staticmethod
    def _generation_of(agent_id: str) -> int:
        match = re.search(r"-g(\d+)-", agent_id or "")
        return int(match.group(1)) if match else 0

    @staticmethod
    def _research_entry(agent_id: str | None, exp_id: str | None) -> bool:
        return bool(agent_id and exp_id) and not any(
            re.search(r"(?:^|[-_])(?:e2e|smoke)(?:$|[-_])", value, re.IGNORECASE)
            for value in (agent_id, exp_id)
        )

    def _has_evidence(self) -> bool:
        """Any pickable lineage evidence: submissions, finished runs, findings."""
        if self._submitted:
            return True
        try:
            return bool(self.hub.events(kind="experiment_finished", limit=5)
                        or self.hub.events(kind="finding", limit=5))
        except Exception:
            return False

    def _evidence_candidates(self, findings: list) -> list[dict]:
        """Synthesize pickable lineages from pre-verdict evidence so the main
        agent can exploit before the first verdict lands."""
        cands: dict[str, dict] = {}
        for aid, exps in self._submitted.items():
            for exp in exps:
                cands[exp] = {"exp_id": exp, "agent_id": aid, "submitted": True}
        try:
            for ev in self.hub.events(kind="experiment_finished", limit=60):
                p = ev.get("payload") or {}
                exp, aid = p.get("exp_id"), ev.get("agent_id")
                if exp and aid and p.get("status") == "ok":
                    cands.setdefault(exp, {"exp_id": exp, "agent_id": aid, "status": "ok"})
        except Exception:
            pass
        for ev in findings:
            p = ev.get("payload") or {}
            exp, aid = p.get("exp_id"), ev.get("agent_id")
            if exp and aid:
                cands.setdefault(exp, {"exp_id": exp, "agent_id": aid, "status": "finding"})
        return list(cands.values())[:25]

    def _main_agent_notes(self) -> str:
        """Drain queued operator steer into a notes block for the main agent."""
        if not self._main_steer:
            return ""
        notes = "Operator direction (steered by the human operator):\n" + \
            "\n".join(f"- {m}" for m in self._main_steer)
        self._main_steer.clear()
        return notes

    def _select_parent(self, leaderboard: list, island: int) -> dict | None:
        """Main agent selection: LLM reads recent finding summaries + verdicts and picks the
        most promising lineage — failed verdicts included. Softmax is the fallback."""
        candidates = [c for c in leaderboard if c.get("exp_id") or c.get("id")]
        findings = [ev for ev in self.hub.events(kind="finding", limit=40)
                    if self._research_entry(ev.get("agent_id"), (ev.get("payload") or {}).get("exp_id"))]
        if not candidates:
            candidates = self._evidence_candidates(findings)
        if not candidates:
            return None
        submissions = {
            "submitted": {aid: exps for aid, exps in self._submitted.items()},
            "not_submitted": sorted(set(self.agents) - set(self._submitted)),
        }
        notes = self.seed_notes
        operator_notes = self._main_agent_notes()
        if operator_notes:
            notes += "\n\n" + operator_notes
        pick = None
        used_model = self.orchestrator_model_id
        if findings or candidates:
            pick = llm.pick_promising(
                self.orchestrator_model_id, findings, candidates,
                reasoning_effort="high", extra_notes=notes,
                submissions=submissions,
                on_429=lambda n, recovered: self.hub.event(
                    "finding", agent_id="orchestrator",
                    payload={"kind": "llm_429", "model": self.orchestrator_model_id,
                             "count": n, "recovered": recovered}),
                on_attention=self._attention)
            if pick is None:
                # Giga-brain unreachable -> same failover the agents get.
                used_model = llm.SUBQ_MODEL_ID
                self.log("main agent selection: orchestrator model failed; failing over to SubQ")
                self.hub.event("provider_switch", payload={
                    "from": self.orchestrator_model_id, "to": llm.SUBQ_MODEL_ID,
                    "reason": "orchestrator model call failed", "turn": -1})
                pick = llm.pick_promising(
                    llm.SUBQ_MODEL_ID, findings, candidates,
                    base_url=llm.SUBQ_URL, on_attention=self._attention,
                    extra_notes=notes, submissions=submissions)
                if pick is None:
                    self._attention("orchestrator", "warn",
                        "main agent selection: orchestrator model and SubQ both failed; "
                        "softmax fallback used",
                        "check inference endpoints and SUBQ_API_KEY")
        if isinstance(pick, dict) and pick.get("create_skill"):
            self._try_create_skill(pick["create_skill"], used_model)
        if pick and pick.get("exp_id"):
            exp = str(pick["exp_id"])
            match = next((c for c in candidates
                          if str(c.get("exp_id") or c.get("id")) == exp), None)
            parent = dict(match) if match else {"exp_id": exp, "rating": 0.0}
            if not parent.get("agent_id"):
                parent["agent_id"] = pick.get("agent_id") or next(
                    (f.get("agent_id") for f in reversed(findings)
                     if (f.get("payload") or {}).get("exp_id") == exp
                     and f.get("agent_id")), None)
            if self._research_entry(parent.get("agent_id"), exp):
                self.hub.event("selection", payload={
                    "picked_exp": exp, "picked_agent": parent["agent_id"],
                    "reason": str(pick.get("reason") or "")[:500], "method": "main_agent",
                    "model": used_model,
                    "pool": len(candidates), "findings": len(findings),
                    "in_leaderboard": bool(match)})
                return parent
        picked = ga.pick_parent(leaderboard, island, self.rng)
        if picked:
            self.hub.event("selection", payload={
                "picked_exp": picked.get("exp_id") or picked.get("id"),
                "picked_agent": picked.get("agent_id"), "method": "softmax-fallback",
                "pool": len(candidates), "findings": len(findings)})
        return picked

    def _try_create_skill(self, request: object, model: str) -> None:
        """Main agent asked to distil a winning method into a new injected skill."""
        taken = ga.SKILL_POOL + [ga.CONTRARIAN] + skills_gen.generated_names()
        error = skills_gen.validate(request, taken, time.time())
        if error:
            self.log(f"create_skill rejected ({model}): {error}")
            return
        try:
            record = skills_gen.create(request, model=model)
        except Exception as exc:
            self.log(f"create_skill write failed: {exc}")
            return
        self.log(f"create_skill: '{record['name']}' authored by {model} "
                 f"(evidence: {', '.join(record['evidence'])})")
        self._commit_runs()
        try:
            self.hub.event("skill_created", agent_id="orchestrator", payload={
                "name": record["name"], "description": record["description"],
                "evidence": record["evidence"], "model": model,
                "path": f"skills/generated/{record['name']}/SKILL.md",
                "pool_size": len(skills_gen.generated_names())})
        except Exception as exc:
            self.log(f"skill_created event post failed: {exc}")

    def _read_method(self, agent_id: str, exp_id: str | None) -> str:
        if not agent_id or not exp_id:
            return "(method.md unavailable)"
        for path in (
            RUNS_DIR / agent_id / str(exp_id) / "out" / "method.md",
            RUNS_DIR / agent_id / str(exp_id) / "method.md",
        ):
            if path.exists():
                try:
                    return path.read_text()
                except Exception:
                    pass
        return "(method.md unavailable)"

    def spawn(self, island: int) -> Agent | None:
        plan = self.compose_spawn(island)
        agent = Agent(
            agent_id=plan["agent_id"], island=island, generation=plan["generation"],
            prompt=plan["prompt"], direction=plan["direction"], skills=plan["skills"],
            parent_id=plan["parent_id"], hub=self.hub, model_id=plan["model_id"],
            hub_url=self.hub_url, gateway_url=self.gateway_url,
            log=self.log, max_seconds=self.agent_max_seconds,
            launch_id=self.launch_id,
        )
        self.log(f"[{agent.id}] spawning island={island} gen={agent.generation} "
                 f"dir={plan['direction']['id']} skills={plan['skills']} "
                 f"model={plan['model_id'].split('--')[1].split('-server')[0] if '--' in plan['model_id'] else plan['model_id']} "
                 f"explore={plan['exploring']} parent={plan['parent_id']}")
        if not agent.start():
            return agent
        self.agents[agent.id] = agent
        self.hub.event("agent_spawned", agent_id=agent.id, parent_id=agent.parent_id, payload={
            "island": island, "generation": agent.generation,
            "direction": plan["direction"]["id"], "skills": plan["skills"],
            "model": plan["model_id"], "plateaued": plan["plateaued"],
        })
        self.hub.event("skill_injected", agent_id=agent.id, payload={"skills": plan["skills"]})
        self._persist_agents()
        return agent

    # ---- per-agent supervision ------------------------------------------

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
        supervisor.note_record(agent, record)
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

    def _on_settled(self, agent: Agent, record: dict) -> None:
        agent.turns += 1
        agent.turn_started_t = time.time()
        agent.wrap_nudged = False
        text = record.get("text", "")
        self._append_transcript(agent, {"t": iso_now(), "turn": agent.turns,
                                        "text": text, "idle": record.get("idle")})
        verdict = llm.check_goal(
            self.checker_model_id,
            goal=f"{agent.direction['title']}: {agent.direction['brief']}",
            text=text, activity=agent.last_activity,
            on_429=lambda n, recovered: self.hub.event(
                "finding", agent_id="orchestrator",
                payload={"kind": "llm_429", "model": self.checker_model_id,
                         "count": n, "recovered": recovered}),
            on_attention=self._attention,
        )
        self.log(f"[{agent.id}] turn {agent.turns} settled; goal={verdict['status']} "
                 f"({verdict['reason'][:120]})")
        if verdict["status"] != "not_yet":
            # Not a candidate verdict — those come from the verifier only. Logged as a
            # finding so the timeline shows the goal-checker working.
            self.hub.event("goal_check", agent_id=agent.id, payload={
                "kind": "goal_check", "turn": agent.turns,
                "status": verdict["status"], "reason": verdict["reason"],
            })

        if verdict["status"] == "impossible":
            self._kill_agent(agent, f"goal impossible: {verdict['reason'][:200]}")
            return
        if agent.turns >= MAX_TURNS:
            self._kill_agent(agent, "turn cap reached (generation ends)")
            return
        # Otherwise keep it going. Even "met" gets a follow-up: submit, then extend.
        nudge = verdict.get("next") or "Continue."
        if verdict["status"] == "met":
            nudge = ("Goal marked met. If you already submitted, post an archive finding "
                     "and start a fresh, clearly different experiment — or say DONE to retire.")
        self._persist_session(agent)
        if "DONE" in text[-300:]:
            agent.state = "done"
            return
        agent.send({"cmd": "prompt", "message": nudge})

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
        # Deadline steers toward the deliverable: an agent with no submission
        # is not finished (lifetime = full budget, incl. pre-adopt time).
        if agent.id not in self._submitted:
            elapsed = time.time() - agent.started_at
            lifetime = agent.lifetime_seconds or self.agent_max_seconds
            frac = elapsed / lifetime if lifetime > 0 else 0
            if frac >= SUBMIT_HARD_FRAC and not agent.submit_hard_steered:
                agent.submit_hard_steered = True
                self.log(f"[{agent.id}] {frac:.0%} of lifetime, no submission — submit steer")
                self.hub.event("nudge", agent_id=agent.id, payload={
                    "deadline": True, "frac": round(frac, 2),
                    "reason": "submit your best run now"})
                agent.send({"cmd": "steer", "message": SUBMIT_HARD_MSG})
            elif frac >= SUBMIT_SOFT_FRAC and not agent.submit_soft_steered:
                agent.submit_soft_steered = True
                self.log(f"[{agent.id}] {frac:.0%} of lifetime, no submission — build steer")
                self.hub.event("nudge", agent_id=agent.id, payload={
                    "deadline": True, "frac": round(frac, 2),
                    "reason": "build your end-to-end submission now"})
                agent.send({"cmd": "steer", "message": SUBMIT_SOFT_MSG})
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

    ISLAND_TARGET_RE = re.compile(r"^(?:island:?|a)?(\d+)$")

    def _steer_targets(self, target: str) -> list:
        running = [a for a in self.agents.values() if a.state == "running"]
        if target == "all":
            return running
        m = self.ISLAND_TARGET_RE.match(target.strip().lower())
        if m:
            return [a for a in running if a.island == int(m.group(1))]
        return [a for a in running if a.id == target]

    def _refresh_submissions(self) -> None:
        """Track which agents have a candidate_submitted event (the deliverable)."""
        try:
            for ev in self.hub.events(kind="candidate_submitted", limit=0):
                aid = ev.get("agent_id")
                if not aid:
                    continue
                exps = self._submitted.setdefault(aid, [])
                exp = (ev.get("payload") or {}).get("exp_id")
                if exp and exp not in exps:
                    exps.append(exp)
        except Exception:
            pass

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
                self.log(f"operator steer -> main agent (next selection prompt): {message[:120]}")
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

    def _commit_runs(self) -> None:
        try:
            modal.Volume.from_name(RUNS_VOLUME).commit()
        except Exception:
            pass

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
                         f"{ack.get('drained', '?')}/{ack.get('total', '?')} "
                         f"drivers drained")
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
            entry = index.get(m["id"]) or {}
            sid = m.get("sandbox_id") or entry.get("sandbox_id", "")
            cap = entry.get("driver_max_seconds") or m["max_seconds"]
            remaining = max(0, int(cap - (time.time() - m["started_at"])))
            self.log(f"  {m['id']}: island={m['island']} g{m['generation']} "
                     f"sandbox={sid or 'NOT FOUND'} remaining={remaining}s "
                     f"session={'yes' if entry.get('session_path') else '?'} "
                     f"dir={m['direction_id']} skills={m['skills']}")

    # ---- main loop -------------------------------------------------------

    def run(self) -> int:
        self.log(f"orchestrator start: pop={self.population_size} islands={self.n_islands} "
                 f"hub={self.hub_url or 'NONE'} gateway={self.gateway_url or 'NONE'} "
                 f"deadline={time.strftime('%H:%M', time.gmtime(self.deadline))}Z "
                 f"dry_run={self.dry_run} resume={self.resume_id or 'no'}")
        if self.resume_id:
            self.log(resume.reconstruct(self))
            if self.dry_run:
                self._log_adoption_plan()
                return 0
            if self.deadline <= time.time():
                self.log("resume aborted: original launch deadline already passed")
                return 1
        if self.dry_run:
            for island in range(self.n_islands):
                plan = self.compose_spawn(island)
                self.log(f"[dry-run] {plan['agent_id']} model={plan['model_id']} "
                         f"dir={plan['direction']['id']} skills={plan['skills']} "
                         f"exploring={plan['exploring']}\n--- prompt ---\n"
                         f"{plan['prompt']}\n--- end prompt ---")
            return 0
        if self.hub.killswitch():
            self.log("killswitch ON — launch skipped")
            return 1
        state = modal.Dict.from_name("zerosearch-hub-state")
        self._state_dict = state
        if not self.resume_id:
            # Informational only (hub /budget display): nothing enforces a cap.
            # A resume must not clobber the live run's value.
            state["budget_cap_usd"] = self.budget_cap
        launch_rec = {
            "deadline": self.deadline, "preflight": self.preflight,
            "global_budget_cap": self.global_budget_cap,
            "population": self.population_size, "islands": self.n_islands,
            "model_ids": self.model_ids, "agent_max_seconds": self.agent_max_seconds,
            "budget_cap": self.budget_cap, "started_at": self.started_at,
        }
        if self.resume_id:
            try:
                launch_rec = {**(state.get(f"launch:{self.launch_id}") or {}),
                              **launch_rec, "resumed_at": time.time()}
            except Exception:
                pass
        state[f"launch:{self.launch_id}"] = launch_rec
        if not self._take_lease(state):
            return 1
        self._wait_for_handoff(state)
        island_cycle = self._island_cycle
        threads: list[threading.Thread] = []
        main_supervisor = supervisor.Supervisor(self)
        last_killswitch_poll = 0.0
        stopped = False

        if self.resume_id:
            adopted = resume.adopt_all(self)
            for agent in adopted:
                thread = threading.Thread(target=self.supervise, args=(agent,), daemon=True)
                thread.start()
                threads.append(thread)
            self.log(f"adopted {len(adopted)}/{len(self._resume_live)} live agents")

        while time.time() < self.deadline and not stopped:
            # Killswitch / deadline / lease handoff
            if time.time() - last_killswitch_poll > KILLSWITCH_POLL_SECONDS:
                last_killswitch_poll = time.time()
                if self._lease_lost():
                    self.log("orchestrator lease superseded — yielding")
                    self._yield_lease()
                    stopped = True
                    break
                if self.hub.killswitch():
                    self.log("killswitch ON — shutting down population")
                    stopped = True
                    break
                self._poll_operator_steer()
                self._refresh_submissions()
            self._dispatch_verification()
            main_supervisor.maybe_review()
            # Backfill empty slots
            active = [a for a in self.agents.values() if a.state == "running"]
            if len(active) < self.population_size and (not self.preflight or self.seq < self.population_size):
                island = island_cycle % self.n_islands
                island_cycle += 1
                agent = self.spawn(island)
                if agent and agent.state == "running":
                    self.spawn_fail_streak = 0
                    thread = threading.Thread(target=self.supervise, args=(agent,), daemon=True)
                    thread.start()
                    threads.append(thread)
                elif agent:
                    self.spawn_fail_streak += 1
                    if self.spawn_fail_streak >= 3:
                        self._attention("orchestrator", "critical",
                            f"agent spawn failed {self.spawn_fail_streak}x in a row "
                            f"(last: {agent.stop_reason[:200]}) — component crash-loop",
                            "check modal quotas, sandbox image, secrets")
                    self.log(f"[{agent.id}] spawn failed; retrying in 60s")
                    time.sleep(60)
            else:
                time.sleep(10)

        if self._superseded:
            self.log("orchestrator yielding; agents left running for adoption")
            return 0
        for agent in list(self.agents.values()):
            if agent.state == "running":
                self._kill_agent(agent, "orchestrator shutdown / deadline")
        self.log("orchestrator exiting; all agents stopped")
        return 0
