"""zslab-hub: the lab's task graph, findings, loop state, Snap judging, streams.

One ASGI function on one container (single writer):
  - Volume `zslab` at /zslab: append-only JSONL per store (agents, tasks,
    findings, per-agent loop logs, streams, messages)
  - modal.Dict `zslab-hub-state`: small counters (task/finding ids, stream seq)
  - lab/loop/ shipped into the image at /loop; GET /loop serves loop.yaml

Auth: every route except `/` and `/health` needs header `X-Zerosearch-Token`
== the value in Modal Secret `zerosearch-token`.

Deploy:  cd lab/hub && uv run --with modal modal deploy app.py
"""

import json
import os
import tempfile
import threading
import time
from pathlib import Path

import modal

APP_NAME = "zslab-hub"
HUB_VOLUME_NAME = "zslab"
STATE_DICT_NAME = "zslab-hub-state"
HUB_MOUNT = "/zslab"
LOOP_MOUNT = "/loop"

AGENTS_FILE = "agents.jsonl"
TASKS_FILE = "tasks.jsonl"
FINDINGS_FILE = "findings.jsonl"
GATES_FILE = "gates.jsonl"
EVENTS_FILE = "events.jsonl"

COMMIT_INTERVAL_S = 2.0
NOVELTY_MAX_CHARS = 800_000  # ~200K tokens, under Snap's ~250K-token safe state
NOVELTY_ITEM_CHARS = 400
BRIEF_CHARS = 2_000
DEFAULT_THRESHOLD = 0.5
EVENT_LIMIT_DEFAULT = 2000

MINIMAL_LOOP_YAML = """\
version: 1
threshold: 0.5
steps:
  - id: orient
    title: Orient
    instructions: |
      Say what your task asks for, what was already tried and what you will do next.
    criteria:
      task_named: "Does the entry name the task it is working on and say what it asks for?"
      next_action: "Does the entry state a concrete next action?"
  - id: hypothesis
    title: Hypothesis
    instructions: |
      Write the idea and the expected outcome before running anything.
    criteria:
      testable: "Does the entry state a specific, testable claim about what will happen?"
      expected_outcome: "Does it state an expected result that could be wrong?"
  - id: reflect
    title: Reflect
    instructions: |
      Close the cycle: what did it teach, and what happens next?
    criteria:
      lesson: "Does the entry state what this cycle taught?"
      next: "Does it say what the next cycle will do differently?"
gates:
  experiment:
    ready: "Has the agent done orient and written a hypothesis this cycle?"
"""


def _loop_source_dir() -> str:
    """lab/loop/ if it exists, else a minimal loop in a temp dir (pane 1 writes
    lab/loop/ in parallel; never write into it from here)."""
    source = Path(__file__).resolve().parent.parent / "loop"
    if source.is_dir():
        return str(source)
    scratch = Path(tempfile.mkdtemp()) / "loop"
    scratch.mkdir()
    (scratch / "loop.yaml").write_text(MINIMAL_LOOP_YAML)
    return str(scratch)


app = modal.App(APP_NAME)
hub_volume = modal.Volume.from_name(HUB_VOLUME_NAME, create_if_missing=True, version=2)
state = modal.Dict.from_name(STATE_DICT_NAME, create_if_missing=True)

hub_image = (
    modal.Image.debian_slim(python_version="3.12")
    .uv_pip_install("fastapi[standard]", "pyyaml")
    .add_local_file(str(Path(__file__).resolve().parent / "snap.py"), "/root/snap.py")
    .add_local_dir(_loop_source_dir(), LOOP_MOUNT)
)


@app.function(
    image=hub_image,
    volumes={HUB_MOUNT: hub_volume},
    secrets=[modal.Secret.from_name("zerosearch-token"), modal.Secret.from_name("subq-api")],
    scaledown_window=300,
    max_containers=1,
)
@modal.concurrent(max_inputs=64)
@modal.asgi_app()
def api():
    import asyncio
    import re
    import sys
    from datetime import datetime, timezone

    import yaml
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import JSONResponse

    sys.path.insert(0, "/root")
    import snap

    TOKEN = os.environ.get("ZEROSEARCH_TOKEN", "")
    lock = asyncio.Lock()
    data_root = f"{HUB_MOUNT}/hub"
    agents_path = f"{data_root}/{AGENTS_FILE}"
    tasks_path = f"{data_root}/{TASKS_FILE}"
    findings_path = f"{data_root}/{FINDINGS_FILE}"
    gates_path = f"{data_root}/{GATES_FILE}"
    events_path = f"{data_root}/{EVENTS_FILE}"
    loop_root = f"{data_root}/loop"
    streams_root = f"{data_root}/streams"
    messages_root = f"{data_root}/messages"
    for folder in (data_root, loop_root, streams_root, messages_root):
        os.makedirs(folder, exist_ok=True)

    with open(f"{LOOP_MOUNT}/loop.yaml") as handle:
        LOOP = yaml.safe_load(handle) or {}
    STEPS = [step for step in (LOOP.get("steps") or []) if step.get("id")]
    STEP_BY_ID = {step["id"]: step for step in STEPS}
    STEP_IDS = [step["id"] for step in STEPS]
    THRESHOLD = float(LOOP.get("threshold", DEFAULT_THRESHOLD))

    ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")

    def valid_id(value: str) -> bool:
        return bool(value) and ".." not in value and bool(ID_RE.match(value))

    def require_id(value: str, label: str) -> str:
        if not valid_id(value):
            raise HTTPException(400, f"bad {label}: {value!r}")
        return value

    def now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def dict_get(key, default=None):
        return state[key] if key in state else default

    def read_jsonl(path: str) -> list:
        if not os.path.exists(path):
            return []
        records = []
        with open(path) as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue  # a torn last line after a crash must not kill the route
        return records

    def fold(path: str, key: str = "id") -> dict:
        records = {}
        for record in read_jsonl(path):
            record_id = record.get(key)
            if record_id is not None:
                records[record_id] = record
        return records

    def count_lines(path: str) -> int:
        if not os.path.exists(path):
            return 0
        with open(path) as handle:
            return sum(1 for line in handle if line.strip())

    commit_state = {"dirty": False}

    def request_commit() -> None:
        commit_state["dirty"] = True

    def _committer() -> None:
        while True:
            time.sleep(COMMIT_INTERVAL_S)
            if not commit_state["dirty"]:
                continue
            commit_state["dirty"] = False
            try:
                hub_volume.commit()
            except Exception as error:  # a failed commit is retried, nothing is lost yet
                commit_state["dirty"] = True
                print(f"hub: volume commit failed, will retry: {error}", flush=True)

    threading.Thread(target=_committer, daemon=True).start()

    def append(path: str, record: dict) -> None:
        with open(path, "a") as handle:
            handle.write(json.dumps(record, separators=(",", ":")) + "\n")
        request_commit()

    def next_counter(key: str) -> int:
        value = int(dict_get(key, 0)) + 1
        state[key] = value
        return value

    def next_stream_seq(key: str, path: str) -> int:
        stored = dict_get(key)
        if isinstance(stored, int):
            return stored
        return count_lines(path)

    def loop_path(agent_id: str) -> str:
        return f"{loop_root}/{agent_id}.jsonl"

    def stream_path(agent_id: str) -> str:
        return f"{streams_root}/{agent_id}.jsonl"

    def messages_path(agent_id: str) -> str:
        return f"{messages_root}/{agent_id}.jsonl"

    def loop_state(agent_id: str) -> dict:
        entries = read_jsonl(loop_path(agent_id))
        cycle = 1
        done = []
        for entry in entries:
            if not entry.get("ok"):
                continue
            step = entry.get("step")
            if step not in STEP_BY_ID:
                continue
            entry_cycle = int(entry.get("cycle") or cycle)
            if entry_cycle < cycle:
                continue  # a late entry from a cycle that already closed
            if entry_cycle > cycle:
                cycle = entry_cycle
            if step == "reflect":
                cycle = entry_cycle + 1
                done = []
                continue
            if step not in done:
                done.append(step)
        done_set = set(done)
        ordered = [step for step in STEP_IDS if step in done_set]
        current = next((step for step in STEP_IDS if step not in done_set), None)
        return {"cycle": cycle, "steps_done": ordered, "current_step": current, "log": entries}

    def agent_views() -> list:
        agents = fold(agents_path)
        views = []
        for agent_id, record in agents.items():
            loop = loop_state(agent_id)
            views.append({
                "id": agent_id,
                "role": record.get("role"),
                "task_id": record.get("task_id"),
                "status": record.get("status"),
                "cycle": loop["cycle"],
                "steps_done": loop["steps_done"],
                "current_step": loop["current_step"],
                "started_at": record.get("started_at"),
            })
        views.sort(key=lambda view: str(view.get("started_at") or ""))
        return views

    def agent_record(agent_id: str) -> dict | None:
        return fold(agents_path).get(agent_id)

    def task_for_agent(agent: dict) -> dict | None:
        task_id = agent.get("task_id")
        if not task_id:
            return None
        return fold(tasks_path).get(task_id)

    def effective_step(step: dict, role: str | None) -> tuple[str, dict]:
        override = (step.get("role_overrides") or {}).get(role) or {}
        instructions = override.get("instructions", step.get("instructions", ""))
        criteria = override.get("criteria", step.get("criteria") or {})
        return instructions, criteria

    def context_for_agent(agent_id: str) -> dict:
        agent = agent_record(agent_id)
        if not agent:
            raise HTTPException(404, f"unknown agent: {agent_id}")
        loop = loop_state(agent_id)
        cycle = loop["cycle"]
        cycle_log = [entry for entry in loop["log"] if int(entry.get("cycle") or 0) == cycle]
        return {"agent": agent, "loop": loop, "cycle": cycle, "cycle_log": cycle_log,
                "task": task_for_agent(agent)}

    def noul_questions(criteria: dict, prefix: str) -> dict:
        questions = {}
        for name, text in criteria.items():
            questions[name] = {
                "type": "noul",
                "instructions": f"{prefix} criterion '{name}': {text}",
                "criteria": {"true": text, "false": f"The entry does not satisfy: {text}"},
            }
        return questions

    def noul_probabilities(answers: dict, questions: dict) -> dict:
        probabilities = {}
        for name in questions:
            answer = answers.get(name) or {}
            try:
                probabilities[name] = round(float(answer.get("noul", 0.0)), 4)
            except (TypeError, ValueError):
                probabilities[name] = 0.0
        return probabilities

    def last_run_succeeded(agent_id: str, exp_id) -> bool:
        """The latest finished run of this experiment ended ok (not a crash)."""
        status = None
        for event in read_jsonl(events_path):
            if event.get("kind") != "experiment_finished" or event.get("agent_id") != agent_id:
                continue
            if (event.get("payload") or {}).get("exp_id") == exp_id:
                status = (event.get("payload") or {}).get("status")
        return status == "ok"

    def last_allowed_gate(agent_id: str, exp_id) -> str | None:
        """Timestamp of the last allowed gate for this agent, ignoring a retry
        of the same experiment after a crash (a rerun of a run that succeeded is
        a new experiment). None means no experiment has run yet."""
        retry = bool(exp_id) and not last_run_succeeded(agent_id, exp_id)
        cutoff = None
        for record in read_jsonl(gates_path):
            if record.get("agent_id") != agent_id or not record.get("allow"):
                continue
            if retry and record.get("exp_id") == exp_id:
                continue
            stamp = record.get("t")
            if stamp and (cutoff is None or stamp > cutoff):
                cutoff = stamp
        return cutoff

    hub_api = FastAPI(title=APP_NAME)

    @hub_api.middleware("http")
    async def auth(request: Request, call_next):
        if request.url.path in ("/", "/health"):
            return await call_next(request)
        if not TOKEN or request.headers.get("x-zerosearch-token") != TOKEN:
            return JSONResponse({"error": "missing or bad X-Zerosearch-Token"}, status_code=401)
        return await call_next(request)

    @hub_api.get("/")
    def root():
        return {"ok": True, "service": APP_NAME}

    @hub_api.get("/health")
    def health():
        return {"ok": True, "service": APP_NAME, "loop_version": LOOP.get("version")}

    # ---- the research loop -------------------------------------------------

    @hub_api.get("/loop")
    def get_loop():
        return LOOP

    @hub_api.get("/loop/{agent_id}")
    def get_loop_state(agent_id: str):
        require_id(agent_id, "agent id")
        return loop_state(agent_id)

    @hub_api.post("/loop/{agent_id}/done")
    async def loop_done(agent_id: str, request: Request):
        require_id(agent_id, "agent id")
        body = await request.json()
        step_id = str(body.get("step") or "")
        entry = body.get("entry")
        if step_id not in STEP_BY_ID:
            raise HTTPException(404, f"unknown step: {step_id!r}")
        if not isinstance(entry, str) or not entry.strip():
            raise HTTPException(400, "entry must be a non-empty string")

        context = context_for_agent(agent_id)
        cycle = context["cycle"]
        step = STEP_BY_ID[step_id]
        role = context["agent"].get("role")
        instructions, criteria = effective_step(step, role)
        questions = noul_questions(criteria, f"Step {step.get('title') or step_id}:")
        state_object = {
            "agent": {"id": agent_id, "role": role},
            "task": context["task"],
            "step": {"id": step_id, "title": step.get("title"), "instructions": instructions},
            "entry": entry,
            "cycle": cycle,
            "cycle_log": context["cycle_log"],
        }

        if questions:
            answers = await asyncio.to_thread(snap.decide, state_object, questions)
            if answers is None:
                failed = [{"name": name, "question": text, "p_yes": None}
                          for name, text in criteria.items()]
                return JSONResponse(
                    {"ok": False, "error": "snap unavailable", "failed": failed,
                     "next_step": context["loop"]["current_step"], "cycle": cycle},
                    status_code=502,
                )
            probabilities = noul_probabilities(answers, questions)
            failed = [{"name": name, "question": criteria[name], "p_yes": probabilities[name]}
                      for name in criteria if probabilities[name] < THRESHOLD]
        else:
            probabilities = {}
            failed = []
        ok = not failed

        async with lock:
            current = loop_state(agent_id)
            if current["cycle"] != cycle:
                raise HTTPException(409, "the cycle changed while Snap was judging; retry")
            append(loop_path(agent_id), {
                "t": now(), "cycle": cycle, "step": step_id, "entry": entry,
                "ok": ok, "failed": failed, "p": probabilities,
            })
            after = loop_state(agent_id)
        return {"ok": ok, "failed": failed, "next_step": after["current_step"],
                "cycle": after["cycle"], "p": probabilities}

    @hub_api.post("/gate/experiment")
    async def gate_experiment(request: Request):
        body = await request.json()
        agent_id = str(body.get("agent_id") or "")
        require_id(agent_id, "agent id")
        exp_id = body.get("exp_id")
        context = context_for_agent(agent_id)
        role = context["agent"].get("role")
        cycle = context["cycle"]
        gates = (LOOP.get("gates") or {}).get("experiment") or {}
        cutoff = last_allowed_gate(agent_id, exp_id)

        # orient + hypothesis every cycle; the back half of the loop only after
        # an experiment, so a second experiment cannot skip the reading steps.
        required = [step for step in ("orient", "hypothesis") if step in STEP_BY_ID]
        if cycle > 1 or cutoff is not None:
            required += [step for step in ("check_x", "diverge", "data", "reflect")
                         if step in STEP_BY_ID]
        if not required:
            return {"allow": True, "missing": [], "p": 1.0,
                    "reason": "no gated steps in loop.yaml", "answers": {}}

        cycle_entries = context["cycle_log"]
        if cutoff:
            recent_entries = [entry for entry in context["loop"]["log"]
                              if str(entry.get("t") or "") > cutoff]
        else:
            recent_entries = context["loop"]["log"]

        questions = {}
        question_text = {}
        step_instructions = {}
        for step_id in required:
            step = STEP_BY_ID[step_id]
            instructions, _ = effective_step(step, role)
            step_instructions[step_id] = instructions
            if step_id in ("orient", "hypothesis"):
                window = f"in cycle {cycle}"
            else:
                window = "since the last experiment" if cutoff else "at any point"
            text = f"Has the agent sufficiently done '{step_id}' {window}?"
            question_text[step_id] = text
            questions[step_id] = {
                "type": "noul",
                "instructions": f"{text} The step asks: {instructions}",
                "criteria": {
                    "true": f"There is a passing '{step_id}' entry {window} that does the step's work.",
                    "false": f"There is no passing '{step_id}' entry {window}, or it is too thin.",
                },
            }

        state_object = {
            "agent": {"id": agent_id, "role": role},
            "task": context["task"],
            "experiment": {"exp_id": exp_id},
            "cycle": cycle,
            "gate_instructions": gates,
            "required_steps": step_instructions,
            "last_experiment_at": cutoff,
            "cycle_log": cycle_entries,
            "log_since_last_experiment": recent_entries,
            "note": "An entry with ok=true was already accepted by the step judge; failed entries were rejected.",
        }
        answers = await asyncio.to_thread(snap.decide, state_object, questions)
        if answers is None:
            missing = [{"step": step_id, "question": question_text[step_id], "p": None}
                       for step_id in required]
            return JSONResponse(
                {"allow": False, "missing": missing, "p": None,
                 "reason": "snap unavailable", "answers": {}},
                status_code=502,
            )
        probabilities = noul_probabilities(answers, questions)
        missing = [{"step": step_id, "question": question_text[step_id],
                    "p": probabilities[step_id]}
                   for step_id in required if probabilities[step_id] < THRESHOLD]
        allow = not missing
        reason = "ready" if allow else "not sufficiently done: " + ", ".join(
            f"{item['step']} (p={item['p']})" for item in missing)
        async with lock:
            append(gates_path, {"t": now(), "agent_id": agent_id, "exp_id": exp_id,
                                "allow": allow, "p": probabilities})
        return {"allow": allow, "missing": missing,
                "p": min(probabilities.values()) if probabilities else 1.0,
                "reason": reason, "answers": probabilities}

    # ---- events (gateway + agent activity log) ----------------------------

    @hub_api.post("/events")
    async def post_events(request: Request):
        body = await request.json()
        items = body if isinstance(body, list) else [body]
        if not items or not all(isinstance(item, dict) for item in items):
            raise HTTPException(400, "expected an event object or a list of event objects")
        stamp = now()
        stored = []
        async with lock:
            for item in items:
                event = {**item, "t": item.get("t") or stamp}
                append(events_path, event)
                stored.append(event)
        return {"ok": True, "count": len(stored), "events": stored}

    @hub_api.get("/events")
    def get_events(since: str | None = None, agent_id: str | None = None,
                   kind: str | None = None, limit: int = EVENT_LIMIT_DEFAULT):
        matched = []
        for event in read_jsonl(events_path):
            if since and str(event.get("t") or "") <= since:
                continue
            if agent_id and event.get("agent_id") != agent_id:
                continue
            if kind and event.get("kind") != kind:
                continue
            matched.append(event)
        returned = matched[-limit:] if limit > 0 else matched
        return {"events": returned, "count": len(matched)}

    # ---- agents ------------------------------------------------------------

    @hub_api.get("/agents")
    def list_agents():
        return agent_views()

    @hub_api.post("/agents")
    async def register_agent(request: Request):
        body = await request.json()
        agent_id = require_id(str(body.get("id") or ""), "agent id")
        role = body.get("role")
        if role not in ("director", "researcher"):
            raise HTTPException(400, "role must be director or researcher")
        task_id = body.get("task_id")
        if task_id:
            require_id(str(task_id), "task id")
        stamp = now()
        async with lock:
            existing = fold(agents_path).get(agent_id) or {}
            record = {
                "t": stamp, "id": agent_id, "role": role, "task_id": task_id,
                "status": existing.get("status") or "idle",
                "started_at": existing.get("started_at") or stamp,
            }
            append(agents_path, record)
        return {"ok": True, "agent": record}

    @hub_api.post("/agents/{agent_id}/status")
    async def agent_status(agent_id: str, request: Request):
        require_id(agent_id, "agent id")
        body = await request.json()
        status = str(body.get("status") or "").strip()
        if not status:
            raise HTTPException(400, "status is required")
        async with lock:
            record = fold(agents_path).get(agent_id)
            if not record:
                raise HTTPException(404, f"unknown agent: {agent_id}")
            record = {**record, "t": now(), "status": status}
            append(agents_path, record)
        return {"ok": True, "id": agent_id, "status": status}

    # ---- tasks -------------------------------------------------------------

    @hub_api.get("/tasks")
    def list_tasks(status: str | None = None):
        tasks = list(fold(tasks_path).values())
        if status:
            tasks = [task for task in tasks if task.get("status") == status]
        tasks.sort(key=lambda task: str(task.get("created_at") or ""))
        return tasks

    @hub_api.get("/tasks/{task_id}")
    def get_task(task_id: str):
        require_id(task_id, "task id")
        tasks = fold(tasks_path)
        task = tasks.get(task_id)
        if not task:
            raise HTTPException(404, f"unknown task: {task_id}")
        parents = [tasks[parent_id] for parent_id in task.get("source_task_ids") or []
                   if parent_id in tasks]
        return {**task, "parents": parents}

    @hub_api.post("/tasks")
    async def create_task(request: Request):
        body = await request.json()
        title = str(body.get("title") or "").strip()
        brief = str(body.get("brief") or "").strip()
        if not title:
            raise HTTPException(400, "title is required")
        source_ids = [str(item) for item in body.get("source_task_ids") or []]
        for source_id in source_ids:
            require_id(source_id, "source task id")
        created_by = body.get("created_by")

        async with lock:
            existing = list(fold(tasks_path).values())
        novel, closest, closest_probabilities = 1.0, "none", {}
        if existing:
            ordered = sorted(existing, key=lambda task: str(task.get("created_at") or ""),
                             reverse=True)
            items = [f"[{task['id']}] {task.get('title', '')}\n"
                     f"{(task.get('brief') or '')[:NOVELTY_ITEM_CHARS]}" for task in ordered]
            state_object = {
                "new_task": {"title": title, "brief": brief[:BRIEF_CHARS],
                             "source_task_ids": source_ids},
                "existing_tasks": snap.fit(items, NOVELTY_MAX_CHARS),
            }
            questions = {
                "novel": {
                    "type": "noul",
                    "instructions": "Is this new task meaningfully different from every existing task?",
                    "criteria": {"true": "It asks for work no existing task covers.",
                                 "false": "An existing task already covers this work."},
                },
                "closest": {
                    "type": "choice",
                    "instructions": "Which existing task is closest to the new one?",
                    "criteria": {task["id"]: task.get("title") or task["id"]
                                 for task in ordered} | {"none": "No existing task is close."},
                },
            }
            answers = await asyncio.to_thread(snap.decide, state_object, questions)
            if answers is None:
                return JSONResponse({"ok": False, "error": "snap unavailable"}, status_code=502)
            novel = float((answers.get("novel") or {}).get("noul", 0.0))
            closest_answer = answers.get("closest") or {}
            closest = closest_answer.get("choice") or "none"
            closest_probabilities = closest_answer.get("probabilities") or {}
            if novel < THRESHOLD:
                return {"ok": False, "duplicate_of": None if closest == "none" else closest,
                        "p_novel": round(novel, 4), "closest": closest,
                        "closest_probabilities": closest_probabilities}

        stamp = now()
        async with lock:
            task = {
                "t": stamp, "created_at": stamp, "id": f"task-{next_counter('task_seq'):04d}",
                "title": title, "brief": brief, "source_task_ids": source_ids,
                "created_by": created_by, "status": "open", "agent_id": None,
                "outcome": None,
            }
            append(tasks_path, task)
        return {"ok": True, "task_id": task["id"], "p_novel": round(novel, 4),
                "closest": closest, "closest_probabilities": closest_probabilities}

    @hub_api.post("/tasks/{task_id}/claim")
    async def claim_task(task_id: str, request: Request):
        require_id(task_id, "task id")
        body = await request.json()
        agent_id = require_id(str(body.get("agent_id") or ""), "agent id")
        stamp = now()
        async with lock:
            task = fold(tasks_path).get(task_id)
            if not task:
                raise HTTPException(404, f"unknown task: {task_id}")
            if task.get("status") != "open":
                return JSONResponse({"error": f"task is {task.get('status')}, not open"},
                                    status_code=409)
            record = {**task, "t": stamp, "status": "claimed", "agent_id": agent_id,
                      "claimed_at": stamp}
            append(tasks_path, record)
        return {"ok": True, "task": record}

    @hub_api.post("/tasks/{task_id}/close")
    async def close_task(task_id: str, request: Request):
        require_id(task_id, "task id")
        body = await request.json()
        agent_id = body.get("agent_id")
        outcome = str(body.get("outcome") or "").strip()
        stamp = now()
        async with lock:
            task = fold(tasks_path).get(task_id)
            if not task:
                raise HTTPException(404, f"unknown task: {task_id}")
            if task.get("status") == "closed":
                return {"ok": True, "task": task}
            record = {**task, "t": stamp, "status": "closed", "outcome": outcome,
                      "closed_by": agent_id, "closed_at": stamp}
            append(tasks_path, record)
        return {"ok": True, "task": record}

    # ---- findings ----------------------------------------------------------

    @hub_api.get("/findings")
    def list_findings(novel: int = 0):
        findings = list(fold(findings_path).values())
        findings.sort(key=lambda finding: str(finding.get("created_at") or ""))
        if novel:
            findings = [finding for finding in findings
                        if float(finding.get("novel") or 0.0) >= THRESHOLD]
        return findings

    @hub_api.post("/findings")
    async def create_finding(request: Request):
        body = await request.json()
        agent_id = require_id(str(body.get("agent_id") or ""), "agent id")
        task_id = body.get("task_id")
        if task_id:
            require_id(str(task_id), "task id")
        title = str(body.get("title") or "").strip()
        summary = str(body.get("summary") or "").strip()
        if not title or not summary:
            raise HTTPException(400, "title and summary are required")

        async with lock:
            existing = list(fold(findings_path).values())
        novel, wedge, closest, closest_probabilities = 1.0, 1.0, "none", {}
        if existing:
            ordered = sorted(existing,
                             key=lambda finding: str(finding.get("created_at") or ""),
                             reverse=True)
            items = [f"[{finding['id']}] {finding.get('title', '')}\n"
                     f"{(finding.get('summary') or '')[:NOVELTY_ITEM_CHARS]}"
                     for finding in ordered]
            state_object = {
                "new_finding": {"title": title, "summary": summary[:BRIEF_CHARS],
                                "task_id": task_id},
                "existing_findings": snap.fit(items, NOVELTY_MAX_CHARS),
            }
            questions = {
                "novel": {
                    "type": "noul",
                    "instructions": "Is this finding new compared with the existing findings?",
                    "criteria": {"true": "It says something the team does not already know.",
                                 "false": "An existing finding already says this."},
                },
                "wedge": {
                    "type": "noul",
                    "instructions": "Does this finding change what the team should believe or do next?",
                    "criteria": {"true": "It changes a belief or the next action.",
                                 "false": "It is interesting but changes nothing."},
                },
                "closest": {
                    "type": "choice",
                    "instructions": "Which existing finding is closest to the new one?",
                    "criteria": {finding["id"]: finding.get("title") or finding["id"]
                                 for finding in ordered} | {"none": "No existing finding is close."},
                },
            }
            answers = await asyncio.to_thread(snap.decide, state_object, questions)
            if answers is None:
                return JSONResponse({"ok": False, "error": "snap unavailable"}, status_code=502)
            novel = float((answers.get("novel") or {}).get("noul", 0.0))
            wedge = float((answers.get("wedge") or {}).get("noul", 0.0))
            closest_answer = answers.get("closest") or {}
            closest = closest_answer.get("choice") or "none"
            closest_probabilities = closest_answer.get("probabilities") or {}
            if novel < THRESHOLD:
                return {"ok": False, "duplicate_of": None if closest == "none" else closest,
                        "p_novel": round(novel, 4), "p_wedge": round(wedge, 4),
                        "closest": closest, "closest_probabilities": closest_probabilities}

        stamp = now()
        async with lock:
            finding = {
                "t": stamp, "created_at": stamp,
                "id": f"finding-{next_counter('finding_seq'):04d}",
                "agent_id": agent_id, "task_id": task_id, "title": title,
                "summary": summary, "exp_id": body.get("exp_id"),
                "novel": round(novel, 4), "wedge": round(wedge, 4),
                "duplicate_of": None if closest == "none" else closest,
            }
            append(findings_path, finding)
        return {"ok": True, "finding_id": finding["id"], "novel": finding["novel"],
                "wedge": finding["wedge"], "duplicate_of": finding["duplicate_of"],
                "closest_probabilities": closest_probabilities}

    # ---- live view: streams + messages -------------------------------------

    @hub_api.post("/agents/{agent_id}/stream")
    async def post_stream(agent_id: str, request: Request):
        require_id(agent_id, "agent id")
        body = await request.json()
        records = body if isinstance(body, list) else (body.get("records") if isinstance(body, dict) else None)
        if not isinstance(records, list):
            raise HTTPException(400, "expected a list of Pi RPC records")
        path = stream_path(agent_id)
        key = f"seq:stream:{agent_id}"
        stamp = now()
        async with lock:
            seq = next_stream_seq(key, path)
            with open(path, "a") as handle:
                for record in records:
                    seq += 1
                    handle.write(json.dumps({"seq": seq, "t": stamp, "record": record},
                                            separators=(",", ":")) + "\n")
            state[key] = seq
            request_commit()
        return {"ok": True, "last_seq": seq, "appended": len(records)}

    @hub_api.get("/agents/{agent_id}/stream")
    def get_stream(agent_id: str, after: int = 0):
        require_id(agent_id, "agent id")
        records = [item for item in read_jsonl(stream_path(agent_id))
                   if int(item.get("seq") or 0) > after]
        last_seq = records[-1]["seq"] if records else after
        return {"records": records, "last_seq": last_seq}

    @hub_api.post("/agents/{agent_id}/messages")
    async def post_message(agent_id: str, request: Request):
        require_id(agent_id, "agent id")
        body = await request.json()
        text = str(body.get("text") or "").strip()
        if not text:
            raise HTTPException(400, "text is required")
        sender = str(body.get("from") or "operator")
        path = messages_path(agent_id)
        key = f"seq:messages:{agent_id}"
        stamp = now()
        async with lock:
            seq = next_stream_seq(key, path) + 1
            message = {"seq": seq, "t": stamp, "text": text, "from": sender}
            append(path, message)
            state[key] = seq
        return {"ok": True, "message": message}

    @hub_api.get("/agents/{agent_id}/messages")
    def get_messages(agent_id: str, after: int = 0):
        require_id(agent_id, "agent id")
        messages = [item for item in read_jsonl(messages_path(agent_id))
                    if int(item.get("seq") or 0) > after]
        last_seq = messages[-1]["seq"] if messages else after
        return {"messages": messages, "last_seq": last_seq}

    return hub_api
