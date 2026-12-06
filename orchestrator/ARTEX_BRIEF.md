# Build: ARTEX-style orchestrator mode (`--mode artex`)

Repo: /Users/steve/Documents/Files/code/zerosearch. Python, uv. Read `orchestrator/core.py`,
`orchestrator/briefs.py`, `orchestrator/zs`, `orchestrator/run.py`, `orchestrator/app.py`,
`sandbox/pi_sandbox.py` first. Keep code flat, small functions, no mocks. Do NOT deploy, do NOT
run anything against Modal, do NOT commit. Additive: the existing mode must keep working.

## Design (what the user wants)
Like ARTEX: no goal checker, no supervisor review loop, no judge voting, no automatic
verification queue, no GA parent selection, no automatic slot backfill. Instead:
- The **main orchestrator is itself a Pi agent** running model `subq-savant-latest`
  (provider `subq`, 4M context) in its own Modal Sandbox, created exactly like sub-agents
  (reuse `core.Agent`). Agent id `<launch_id>-main`. It lives until the launch deadline.
- **Sub-agents report when they judge it appropriate** (`zs report "<text>"`, plus their
  existing `zs archive post` findings and `zs submit`). Every report is forwarded to the main
  agent as a message. The main agent decides what to do.
- The main agent acts through `zs` commands that post hub events; the Python orchestrator
  executes them.

## Files to change / add

### 1. `orchestrator/artex.py` (new): `class ArtexOrchestrator(core.Orchestrator)`
- `run()`: same startup as `Orchestrator.run` (resume reconstruct, killswitch check, launch
  record in the state Dict, `_take_lease`, `_wait_for_handoff`, `resume.adopt_all`) but:
  - If no live main agent was adopted, spawn the main agent (see below).
  - Loop until deadline/killswitch/lease lost/`_spend_watch()`: every 15 s
    `_execute_main_commands()` and `_forward_reports()`; keep `_poll_operator_steer()`
    (target `main` -> send as a prompt to the main agent instead of `_main_steer`).
  - Do NOT call `_dispatch_verification`, `supervisor`, or backfill.
  - Shutdown identical to the base class.
- Main agent: `Agent(agent_id=f"{launch}-main", island=-1, generation=0, prompt=MAIN_PROMPT,
  direction={"id":"main","title":"orchestrator","brief":""}, skills=[], parent_id=None,
  model_id="subq-savant-latest", max_seconds=int(deadline-now), ...)`. Supervise with the
  base `supervise` thread. Post `agent_spawned` with `payload.role="main"`.
- `_on_settled(agent, record)`: no `llm.check_goal`. Append transcript, persist session,
  store `agent.last_text = text`.
  - Main agent: do nothing (it waits for the next report message).
  - Sub-agent: if `"DONE"` in the last 300 chars, or turns >= MAX_TURNS, or budget exceeded
    -> finish (state done / `_kill_agent`); else send prompt "Continue. Report with
    `zs report` when you have something the orchestrator should know." 
- `_check_watchdog`: skip entirely for the main agent. For sub-agents call base but set
  `agent.submit_soft_steered = agent.submit_hard_steered = True` first (no submit nagging).
- `_execute_main_commands()`: poll hub events (`self.hub.events(kind=..., limit=0)`), kinds
  `main_spawn`, `main_steer`, `main_kill`, `main_verify`, only from agent_id == main id,
  dedupe by (t, payload) like `_poll_operator_steer` (ignore events before this process
  started only on the very first poll *if resuming*; on a fresh launch process all).
  - `main_spawn {title, brief, model?}`: refuse (post a reply message to main) if running
    sub-agents >= population_size. Else build an Agent with id `self.new_agent_id(0, 1)`,
    direction `{"id": slug(title), "title": title, "brief": brief}`, prompt =
    `briefs.format_artex_prompt(...)` (see 2), model = `model` if given and in
    `self.model_ids` else round-robin over `self.model_ids`, skills []. Start, register in
    `self.agents`, post `agent_spawned` (same payload shape as base `spawn`), start a
    `supervise` thread, `_persist_agents()`. Reply to main with the new agent id.
  - `main_steer {agent_id, message}`: `agent.send({"cmd":"steer","message":"[Orchestrator] "+msg})`
    + hub `nudge {by:"main_agent"}`.
  - `main_kill {agent_id, reason}`: `_kill_agent`.
  - `main_verify {agent_id, exp_id}`: in a thread,
    `modal.Function.from_name("zerosearch-verifier","verify").spawn(agent_id, exp_id, judge="glm")`
    (single judge, no panel vote). Reply to main with the call id. The verdict arrives later as
    a hub `verdict` event and is forwarded by `_forward_reports`.
  - Every reply to main = `main.send({"cmd":"prompt","message": text})` (driver queues it if busy).
- `_forward_reports()`: poll hub events since the last seen timestamp for kinds
  `report`, `finding`, `candidate_submitted`, `candidate_rejected`, `verdict`,
  `agent_finished`, `agent_killed`, `attention`, `budget_exceeded` whose agent_id starts
  with `f"{launch}-"` and is not the main id. Batch them into ONE message:
  `"[Reports]\n- <short agent label> <kind>: <compact payload, title/summary/text, <=1500 chars each>"`
  plus a one-line status footer: running sub-agents (ids), free slots, spend so far
  (`self._last_spend_total` if set), hours to deadline. For `agent_finished` include the
  agent's `last_text` (last 1500 chars) if known. Send as a prompt to main.
  Skip `finding` payloads with `kind == "goal_check"` or `llm_429`.

### 2. `orchestrator/briefs.py`
- Add `MAIN_PROMPT_TEMPLATE` + `format_main_prompt(launch_id, problem, deadline, population,
  model_ids, budget_cap, global_budget_cap)`. Content: you are the research director of a
  population of Pi research agents on Modal; goal = the problem (PROBLEM.md text: camera poses
  for unposed SF Mapillary street images, then a Gaussian splat; Mapillary computed poses are
  allowed, offline at /data/mapillary_meta); you start with ZERO agents: spawn the first
  wave now (diverse directions, up to `population` at once); reports arrive as messages;
  you decide: spawn new agents (give each a concrete direction + brief, point them to other
  agents' results by id/path under /runs), steer, kill stuck/looping ones, and score a
  promising result on hidden tiles with `zs verify` (costs an A100 run ~$3-5 — use it on
  results you believe are real, not on everything). Keep a running research log in your own
  head/notes (you have a 4M-token context); write a short `/runs/<launch>/main_notes.md`
  every hour. Commands: `zs spawn --title .. --brief ..[--model ..]`, `zs steer --agent ..
  --message ..`, `zs kill --agent .. --reason ..`, `zs verify --agent .. --exp-id ..`,
  `zs agents`, `zs archive search ..`, `zs events --kind ..`, read files under /runs.
  Budget: per-agent `budget_cap`, whole run `global_budget_cap`. Deadline. After acting,
  end your turn and wait; you are woken by the next reports.
- Add `format_artex_prompt(agent_id, direction, problem, deadline, budget_cap)`: reuse
  `PROMPT_TEMPLATE` text but (a) replace the whole "# Your deliverable" paragraph with
  "# Reporting\nYou work for the orchestrator (a research director agent). When you have
  something worth its attention — a result with numbers, a dead end, a blocker, a question,
  or a finished candidate — run `zs report "<concise text with numbers and paths>"`. It reads
  every report and may steer you. A finished candidate = an experiment with the outputs below,
  run through the gateway; mark it with `zs submit --exp-id <id>`. When your direction is
  exhausted, report and end with DONE." (b) drop the lines about "Each agent receives one
  verification", "The verifier judges candidates binary ... submit early and often", and the
  `verdict` line, (c) replace the last "Start now ..." line with "Start now: check the
  archive, pick your first small experiment, run it, report." Implement by string ops on
  `PROMPT_TEMPLATE` with asserts that each replaced substring exists exactly once. Island 0,
  generation 1, no skills/crossover.

### 3. `orchestrator/zs`
Add subcommands (each just `post_event(kind, payload)` and prints the hub status):
`report <text> [--exp-id]` -> kind `report {text, exp_id}`;
`spawn --title --brief [--model]` -> `main_spawn`; `steer --agent --message` -> `main_steer`;
`kill --agent --reason` -> `main_kill`; `verify --agent --exp-id` -> `main_verify`.
The main-only ones need no auth check in zs (the orchestrator only accepts them from the main id).

### 4. `orchestrator/core.py` (minimal)
- In `Agent._create_sandbox`, inside the settings.json branch: if
  `self.model_id.startswith("subq-")` set `settings["defaultProvider"] = "subq"`.
- Nothing else.

### 5. `orchestrator/run.py` + `orchestrator/app.py`
- `run.py start`: add `--mode {ga,artex}` (default `ga`), put `config["mode"]`.
- `app.py run_orchestrator`: if `config.get("mode") == "artex"` use
  `artex.ArtexOrchestrator(config).run()` else the current `Orchestrator`.

### 6. Verify locally (no Modal)
- `python3 -m py_compile` every changed .py; `python3 -c "import ast; ast.parse(open('orchestrator/zs').read())"`.
- A tiny offline test `orchestrator/test_artex.py` that imports `artex` with a stub hub object
  (a plain class returning canned events — this is a test fixture, fine) and checks:
  `_forward_reports` batches two events into one message to a fake main agent (records
  `send` calls) and skips goal_check findings; `_execute_main_commands` routes `main_steer`
  to the right agent and refuses `main_spawn` when slots are full; `format_artex_prompt`
  contains "zs report" and not "Each agent receives one verification".
  Run it with `cd orchestrator && uv run --with modal python test_artex.py`.

When done, print a short summary of files changed and the test output. Stop there.
