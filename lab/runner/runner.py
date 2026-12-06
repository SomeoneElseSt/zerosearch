"""The lab launch: one director + N researchers, scheduled from the task graph.

Flat by design: the director creates tasks, researchers claim them, and this
module only does the plumbing (slots, streams, operator messages, retirement).
There is no GA, reviewer, scout or goal checker here.
"""

import json
import queue
import time
from pathlib import Path

import modal

import scheduler
from agent import RunnerAgent, iso_now

SESSIONS_DIR = Path("/zslab/sessions")
LOGS_DIR = Path("/zslab/logs")
PROBLEM_PATH = Path("/opt/zslab/PROBLEM.md")
PROBLEMS_DIR = Path("/opt/zslab/problems")
PERSONA_PATH = Path("/opt/zslab/agent/persona.md")
STATE_DICT = "zslab-runner-state"
ZSLAB_VOLUME = "zslab"

DIRECTOR_MODEL = "subq-savant-latest"
TICK_SECONDS = 1.0
SCHEDULE_SECONDS = 15
STREAM_FLUSH_SECONDS = 1.0
STREAM_BATCH_RECORDS = 200
MESSAGE_POLL_SECONDS = 3
STOP_CHECK_SECONDS = 15
CONTINUE_PROMPT = "Continue the research loop."

DIRECTOR_TASK = (
    "You are the director. Turn the problem into tasks with "
    "`zs task create --title ... --brief ... [--source-task-ids ...]`, keep the "
    "researchers busy on diverse tasks, read their findings, close tasks that "
    "are done or dead."
)


def read_text(path: Path) -> str:
    try:
        return path.read_text()
    except OSError:
        return ""


class Launch:
    def __init__(self, config: dict, image: modal.Image, hub, log):
        self.launch_id = config["launch_id"]
        # A helper joins an existing launch: no director, its researchers take the
        # parent's tasks and are named <parent>-hNN so they show up in that launch.
        self.parent_launch = config.get("parent_launch") or ""
        self.owner = self.parent_launch or self.launch_id
        self.researcher_letter = config.get("researcher_letter") or ("h" if self.parent_launch else "r")
        self.population = int(config.get("population") or 1)
        self.hours = float(config.get("hours") or 2)
        self.model = config.get("model") or DIRECTOR_MODEL
        self.hub = hub
        self.log = log
        self.image = image
        self.started_at = time.time()
        self.deadline = self.started_at + self.hours * 3600
        self.hub_url = config.get("hub_url", "")
        self.gateway_url = config.get("gateway_url", "")
        self.feed_url = config.get("feed_url", "")
        self.kaggle_url = config.get("kaggle_url", "")
        self.problem_name = config.get("problem") or ""
        self.problem = self._read_problem()
        self.persona = read_text(PERSONA_PATH)

        self.agents: dict[str, RunnerAgent] = {}
        self.slots: dict[str, dict] = {}  # researcher id -> {task_id, started_at}
        self.task_status: dict[str, str] = {}
        self.stream_buffers: dict[str, list] = {}
        self.message_seq: dict[str, int] = {}
        self.researcher_counter = 0
        self.last_schedule = 0.0
        self.last_flush = 0.0
        self.last_message_poll = 0.0
        self.last_stop_check = 0.0
        self.stop_requested = False
        self._state = None
        self._volume = None

    # ---- entry ----------------------------------------------------------

    def run(self) -> int:
        self._state = modal.Dict.from_name(STATE_DICT, create_if_missing=True)
        try:
            self._volume = modal.Volume.from_name(ZSLAB_VOLUME, create_if_missing=True)
        except Exception:
            self._volume = None
        self._record_launch("running")
        self.log(f"lab runner start: launch={self.launch_id} population={self.population} "
                 f"hours={self.hours} model={self.model} hub={self.hub_url or 'NONE'} "
                 f"gateway={self.gateway_url or 'NONE'}")
        if not self.parent_launch and not self._start_director():
            self.log("director did not start; launch aborted")
            self._record_launch("failed")
            return 1
        while time.time() < self.deadline:
            self._drain_agents()
            self._flush_streams()
            self._poll_messages()
            self._maybe_schedule()
            self._check_stop()
            if self.stop_requested:
                self.log("stop requested")
                break
            time.sleep(TICK_SECONDS)
        self._retire_all("launch stopped" if self.stop_requested else "launch deadline")
        self._flush_streams(force=True)
        self._record_launch("stopped" if self.stop_requested else "finished")
        self.log("lab runner exiting")
        return 0

    # ---- launch record --------------------------------------------------

    def _record_launch(self, status: str) -> None:
        if self._state is None:
            return
        try:
            self._state[f"launch:{self.launch_id}"] = {
                "launch_id": self.launch_id, "status": status,
                "started_at": self.started_at, "deadline": self.deadline,
                "population": self.population, "hours": self.hours,
                "model": self.model, "hub_url": self.hub_url,
                "updated_at": time.time(),
            }
        except Exception as error:
            self.log(f"launch record write failed: {error}")

    def _check_stop(self) -> None:
        now = time.time()
        if now - self.last_stop_check < STOP_CHECK_SECONDS or self._state is None:
            return
        self.last_stop_check = now
        try:
            self.stop_requested = bool(self._state.get(f"stop:{self.launch_id}"))
        except Exception:
            self.stop_requested = False

    def _read_problem(self) -> str:
        """The named problem under /opt/zslab/problems, else the default PROBLEM.md."""
        if not self.problem_name:
            return read_text(PROBLEM_PATH)
        text = read_text(PROBLEMS_DIR / f"{self.problem_name}.md")
        if text:
            return text
        self.log(f"problem {self.problem_name!r} not found under {PROBLEMS_DIR}; "
                 f"using {PROBLEM_PATH}")
        return read_text(PROBLEM_PATH)

    # ---- spawning -------------------------------------------------------

    def _persona(self, role: str, task: str) -> str:
        if not self.persona:
            return (f"You are a {role} in the zerosearch research loop.\n\n"
                    f"# The problem\n{self.problem}\n\n# Your task\n{task}")
        return (self.persona.replace("{role}", role)
                .replace("{task}", task).replace("{problem}", self.problem))

    def _agent_config(self, agent_id: str, role: str, task_id: str | None) -> dict:
        return {"hub_url": self.hub_url, "gateway_url": self.gateway_url,
                "feed_url": self.feed_url, "kaggle_url": self.kaggle_url,
                "problem": self.problem_name, "agent_id": agent_id, "role": role,
                "task_id": task_id or ""}

    def _register(self, agent_id: str, role: str, task_id: str | None) -> bool:
        status, body = self.hub.register_agent(agent_id, role, task_id)
        if status != 200:
            self.log(f"[{agent_id}] hub registration failed: {status} {body}")
            return False
        return True

    def _spawn(self, agent_id: str, role: str, task_id: str | None, task_text: str) -> bool:
        remaining = int(self.deadline - time.time())
        if remaining < 120:
            self.log(f"[{agent_id}] not spawned: less than 120s to the deadline")
            return False
        agent = RunnerAgent(
            agent_id=agent_id, role=role,
            prompt=self._persona(role, task_text), model_id=self.model,
            config=self._agent_config(agent_id, role, task_id),
            image=self.image, log=self.log, max_seconds=remaining,
            launch_id=self.launch_id,
        )
        if not agent.start():
            self.hub.set_status(agent_id, "error")
            return False
        self.agents[agent_id] = agent
        self.stream_buffers[agent_id] = []
        self.message_seq[agent_id] = 0
        self.log(f"[{agent_id}] started role={role} task={task_id or '-'} "
                 f"remaining={remaining}s")
        return True

    def _start_director(self) -> bool:
        agent_id = f"{self.launch_id}-director"
        if not self._register(agent_id, "director", None):
            return False
        return self._spawn(agent_id, "director", None, DIRECTOR_TASK)

    def _start_researcher(self, task: dict) -> bool:
        self.researcher_counter += 1
        agent_id = scheduler.next_researcher_id(self.owner, self.researcher_counter,
                                                self.researcher_letter)
        status, body = self.hub.claim_task(task["id"], agent_id)
        if status != 200:
            self.log(f"[{agent_id}] claim {task['id']} failed: {status} {body}")
            return False
        if not self._register(agent_id, "researcher", task["id"]):
            return False
        detail = self.hub.task(task["id"]) or task
        parents = detail.get("parents") or []
        task_text = scheduler.task_brief(detail, parents)
        if not self._spawn(agent_id, "researcher", task["id"], task_text):
            return False
        self.slots[agent_id] = {"task_id": task["id"], "started_at": time.time()}
        self.task_status[task["id"]] = "claimed"
        self.log(f"[{agent_id}] claimed task {task['id']}: {task.get('title', '')}")
        return True

    # ---- scheduling -----------------------------------------------------

    def _maybe_schedule(self) -> None:
        now = time.time()
        if now - self.last_schedule < SCHEDULE_SECONDS:
            return
        self.last_schedule = now
        tasks = self.hub.tasks()
        if tasks:
            self.task_status = {str(t.get("id")): str(t.get("status")) for t in tasks}
        tasks = scheduler.owned_tasks(tasks, self.owner)
        self._reap_researchers()
        running = sum(1 for agent_id in self.slots
                      if self.agents[agent_id].state == "running")
        free = scheduler.free_slots(self.population, running)
        if free <= 0:
            return
        reserved = {slot["task_id"] for slot in self.slots.values()}
        for _ in range(free):
            task = scheduler.pick_open_task(tasks, reserved)
            if task is None:
                return
            reserved.add(task["id"])
            self._start_researcher(task)

    def _reap_researchers(self) -> None:
        for agent_id, slot in list(self.slots.items()):
            agent = self.agents.get(agent_id)
            if agent is None:
                self.slots.pop(agent_id, None)
                continue
            if agent.state != "running":
                self._retire(agent_id, agent.stop_reason or "ended")
                continue
            if self.task_status.get(slot["task_id"]) == "closed":
                self._retire(agent_id, "task closed")

    # ---- records --------------------------------------------------------

    def _drain_agents(self) -> None:
        for agent in list(self.agents.values()):
            self._drain_one(agent)

    def _drain_one(self, agent: RunnerAgent) -> None:
        while True:
            try:
                line = agent.records.get_nowait()
            except queue.Empty:
                return
            if line is None:
                self._agent_exited(agent)
                return
            try:
                record = json.loads(line)
            except (json.JSONDecodeError, TypeError):
                continue
            self.stream_buffers.setdefault(agent.id, []).append(
                {"t": iso_now(), "record": record})
            self._handle_record(agent, record)

    def _handle_record(self, agent: RunnerAgent, record: dict) -> None:
        event = record.get("driver")
        if event == "ready":
            agent.session_id = str(record.get("session_id") or "")
            return
        if event == "settled":
            agent.turns += 1
            self._on_settled(agent, str(record.get("text") or ""),
                             str(record.get("stop_reason") or ""))
            return
        if event == "provider_switch":
            self.log(f"[{agent.id}] provider switch -> {record.get('to')}")
            return
        if event == "error":
            self.log(f"[{agent.id}] driver error: {record.get('message')}")
            self._retire(agent.id, "driver error")

    def _on_settled(self, agent: RunnerAgent, text: str, stop_reason: str) -> None:
        if agent.id not in self.slots:
            if scheduler.done_in(text):
                self._retire(agent.id, "done")
                return
            agent.send({"cmd": "prompt", "message": CONTINUE_PROMPT})
            return
        slot = self.slots[agent.id]
        reason = scheduler.retire_reason(
            text, self.task_status.get(slot["task_id"], ""),
            slot["started_at"], time.time(), agent.max_seconds)
        if reason:
            self._retire(agent.id, reason)
            return
        if stop_reason in ("error", "aborted", "length"):
            self.log(f"[{agent.id}] settled with stop_reason={stop_reason}")
        agent.send({"cmd": "prompt", "message": CONTINUE_PROMPT})

    def _agent_exited(self, agent: RunnerAgent) -> None:
        if agent.state == "running":
            agent.state = "done"
            try:
                agent.exit_code = agent.proc.poll() if agent.proc else None
            except Exception:
                agent.exit_code = None
        self.log(f"[{agent.id}] driver exited state={agent.state} "
                 f"reason={agent.stop_reason or 'ended'}")
        if agent.id in self.slots:
            self._retire(agent.id, agent.stop_reason or "ended")

    # ---- retirement -----------------------------------------------------

    def _retire(self, agent_id: str, reason: str) -> None:
        agent = self.agents.get(agent_id)
        if agent is None:
            return
        self.slots.pop(agent_id, None)
        if agent.state == "stopped":
            return
        self.log(f"[{agent_id}] retiring: {reason}")
        saved = agent.save_session(SESSIONS_DIR / self.launch_id / agent_id)
        agent.kill(reason)
        self.hub.set_status(agent_id, "stopped")
        self.log(f"[{agent_id}] retired ({'session saved' if saved else 'session not saved'})")
        self._commit_volume()

    def _retire_all(self, reason: str) -> None:
        for agent_id, agent in list(self.agents.items()):
            if agent.state == "running":
                self._retire(agent_id, reason)

    def _commit_volume(self) -> None:
        if self._volume is None:
            return
        try:
            self._volume.commit()
        except Exception as error:
            self.log(f"zslab volume commit failed: {error}")

    # ---- streams --------------------------------------------------------

    def _flush_streams(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self.last_flush < STREAM_FLUSH_SECONDS:
            return
        self.last_flush = now
        for agent_id, buffer in self.stream_buffers.items():
            if not buffer:
                continue
            batch = buffer[:STREAM_BATCH_RECORDS]
            del buffer[:STREAM_BATCH_RECORDS]
            if not self.hub.post_stream(agent_id, batch):
                self.log(f"[{agent_id}] stream post failed ({len(batch)} records dropped)")

    # ---- operator messages ----------------------------------------------

    def _poll_messages(self) -> None:
        now = time.time()
        if now - self.last_message_poll < MESSAGE_POLL_SECONDS:
            return
        self.last_message_poll = now
        for agent_id, agent in self.agents.items():
            if agent.state != "running":
                continue
            body = self.hub.messages(agent_id, self.message_seq.get(agent_id, 0))
            messages = body.get("messages") or []
            for message in messages:
                text = str(message.get("text") or "").strip()
                if text:
                    agent.send({"cmd": "steer", "message": f"[Operator] {text}"})
                seq = message.get("seq")
                if isinstance(seq, int):
                    self.message_seq[agent_id] = max(self.message_seq.get(agent_id, 0), seq)
            last_seq = body.get("last_seq")
            if isinstance(last_seq, int):
                self.message_seq[agent_id] = max(self.message_seq.get(agent_id, 0), last_seq)
