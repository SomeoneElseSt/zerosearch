# Runner (`lab/runner/`) status

Modal app `zslab-runner` (function `run_launch`), deployed and tested against the
real `zslab-hub`. Local CLI: `lab/runner/launch.py`.

## What works

- **One long-running function per launch** (`run_launch`, 24 h timeout). Launch id
  `lab-<6 hex>`; the record lives in `modal.Dict zslab-runner-state`
  (`launch:<id>`), plus a `stop:<id>` flag read every 15 s.
- **Director**: registers `lab-<launch>-director` (role director) on the hub and
  starts it with the one persona (`lab/agent/persona.md`, `{role}`/`{task}`/
  `{problem}` filled from `PROBLEM.md`), model `subq-savant-latest`.
- **Researcher scheduler**: every 15 s it reads `GET /tasks`, keeps only tasks
  this launch owns (`created_by` starts with `lab-<launch>-`, so shared hub smoke
  tasks are never picked up), and while running researchers < population it
  claims a task, registers `lab-<launch>-rNN`, and starts it with the task (and
  its parents) as `{task}`. A researcher is retired on DONE, task closed, driver
  exit or timeout; the slot frees immediately.
- **Sandbox tooling**: the runner image carries `lab/zs` (`/opt/zslab/zs`, linked
  to `/usr/local/bin/zs`), `lab/loop` (skills), `lab/agent` (persona + Pi
  extensions), `lab/runner/driver.py`, `sandbox/worker` docs and `PROBLEM.md`.
  Each sandbox gets `/opt/zslab/config.json`
  `{hub_url, gateway_url, feed_url, agent_id, role, task_id}`, the Pi extensions
  in `~/.pi/agent/extensions/`, loop skills in `~/.pi/agent/skills/`, secrets
  `pi-modal-proxy-token`, `zerosearch-token`, `subq-api`, `perplexity-api`
  (optional ones logged when missing) and the volumes `/runs` (zerosearch-runs)
  and `/data` (cityzero-sf, read-only).
- **Streams**: every Pi RPC record is buffered per agent and posted to
  `POST /agents/<id>/stream` in batches (~1 s, 200 records).
- **Operator messages**: `GET /agents/<id>/messages?after=<seq>` every 3 s,
  delivered to the driver as a steer prefixed `[Operator]`.
- **Settle rule**: a settled turn without DONE gets exactly one prompt,
  `Continue the research loop.` (no other nagging).
- **Retirement**: session JSONL is copied out of the sandbox to Volume `zslab`
  (`/zslab/sessions/<launch>/<agent>/`) *before* the sandbox is terminated, then
  the hub status is set to `stopped`. Deadline or `launch.py stop` retires all
  agents. Runner logs go to stdout and `/zslab/logs/<launch>.log`.

## How it was tested

- `python3 -m unittest lab/runner/test_scheduler.py` (11 tests): slot math,
  researcher ids, task picking, launch ownership, DONE/closed/timeout retirement,
  task brief with parents.
- `modal deploy lab/runner/app.py`, then two 10-minute launches against the
  deployed hub/gateway/feed:
  - `lab-e72f9d` (population 2): the director created `task-0003` and `task-0004`,
    `r01` and `r02` claimed them within seconds, and `launch.py stop` retired all
    three agents with their sessions saved.
  - `lab-fdb579` (population 1): first launch; it exposed the shared-smoke-task
    leak and an ordering bug (session copy after sandbox termination), both fixed
    and re-tested above.
- Residue in the shared hub from the earlier test runs: `task-0001`/`task-0002`
  (hub smoke tasks) were claimed by stopped test researchers; `task-0003`/`0004`
  are claimed by the stopped `lab-e72f9d` researchers.

## What is left

- No director respawn: if the director driver exits before the deadline the
  launch keeps scheduling until the deadline but has no task creator. Deliberate
  minimalism (the brief asks for one director), easy to add.
- `cmd_experiment.py`/`cmd_lit.py`/`cmd_runs.py` are listed under this pane in the
  contract but under the gateway pane in brief 5; they live in `lab/zs/` (written
  by that pane) and the runner simply installs `lab/zs` as-is. Nothing in
  `lab/runner/` duplicates them.
- The image includes whatever `lab/zs`, `lab/loop` and `lab/agent` contained at
  deploy time; redeploy after those panes change.
- No end-to-end GPU experiment was run from a lab agent (cost); the gateway gate
  is the gateway pane's test.
