# Brief 4: the runner (director + researchers in Sandboxes)
Read `lab/CONTRACT.md` first. You own `lab/runner/`.

Read `orchestrator/core.py` (Agent: sandbox create, tooling install, driver launch, send, records), `orchestrator/driver.py`, `orchestrator/director.py` (only for how it executes commands; we are NOT copying its logic), `sandbox/pi_sandbox.py`. Reuse by importing or copying into `lab/runner/` — do not edit those files.

Build `lab/runner/app.py` (Modal app `zslab-runner`) + `lab/runner/launch.py` (local CLI: `uv run lab/runner/launch.py start --population 3 --hours 2 [--model subq-savant-latest]`, `status`, `stop`):
1. One long-running function per launch. Launch id `lab-<6 hex>`. Registers + starts the director (`lab-<launch>-director`, role director, model subq-savant-latest) with persona `lab/agent/persona.md` filled for role=director and PROBLEM.md as {problem}.
2. Researchers: poll hub `GET /tasks` every 15 s; for each open task while running researchers < population: create `lab-<launch>-rNN`, claim the task, start it with the same persona filled for role=researcher and the task (+ its parent tasks) as {task}. When a researcher ends (DONE / task closed / timeout), mark it and free the slot. That is the whole scheduler: no GA, no reviewer, no scout, no goal checker.
3. Every agent sandbox gets: lab `zs` (`lab/zs/` -> `/opt/zslab/zs` on PATH as `zs`), `/opt/zslab/config.json`, Pi extensions `lab/agent/extensions/*.ts` installed where Pi loads extensions (see how sandbox/agent/extensions are installed for the live agents), `lab/loop/` skills, worker docs like today, secrets as core.Agent does.
4. Stream every Pi RPC record of every agent to the hub (`POST /agents/<id>/stream`, batched ~1 s). Poll `GET /agents/<id>/messages` every 3 s and deliver operator messages as a steer (driver `{"cmd":"steer"}`), prefixed `[Operator]`.
5. When an agent settles without DONE, send "Continue the research loop." (no other nagging). Deadline / stop -> retire all agents, save sessions to Volume `zslab`.
6. Test: deploy and start a 1-researcher, 20-minute launch once the hub (pane 2) is deployed — check `lab/hub/STATUS.md` for its URL; until then build and unit-test the scheduler logic. Stop it after you see the director create a task and a researcher pick it up. Mind cost: small population only.
Write `lab/runner/STATUS.md`. Reply DONE.
