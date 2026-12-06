# Brief 9: lab steward (take over from true-bench)

You replace the Claude session `true-bench` as the operator of the lab harness until the demo
(submission 20:30 UTC today). The user reads your pane directly: post short plain-English
updates there when something matters (a finding, a crash, a stuck agent, a Kaggle score), and
at least every ~30 minutes. Lead with what happened, not how. No updates for routine noise.
Read `lab/CONTRACT.md` first. Its rules apply.

## Hard rules
- Never read or print secrets (.env, tokens). Anything needing a token runs inside Modal.
- Never touch the live apps `zerosearch-*` or the verifier, or the live splat run `816a5b30`
  (owned by `woolly-gong`). Never edit `frontend/` (someone else is restyling it).
- Never `modal app stop`. Never `modal run` against a deployed app name (deploy, or use a
  throwaway app name). Research agents must never see hidden-tile verifier details.
- No commits. No installs on this machine. uv for Python.

## What is running
- City lab launch `lab-6ac991` (director + researcher r04, a second researcher slot; the
  splats/city 3D problem in `PROBLEM.md`). Apps: `zslab-hub`, `zslab-gateway` (2-GPU cap),
  `zslab-feed`, `zslab-runner`, `zslab-web` (public UI:
  https://stiven-martinez--zslab-web-web.us-east.modal.run).
- Read everything without a token through the UI proxy:
  `curl -s https://stiven-martinez--zslab-web-web.us-east.modal.run/api/<route>` with routes
  `agents`, `tasks`, `findings`, `events`, `loop/<agent_id>`, `agents/<id>/stream`.
- Steer an agent: `POST /api/agents/<id>/messages` with JSON `{"text": "...", "from": "operator"}`.
- Runner CLI (run from `lab/runner`): `uv run --with modal python launch.py status|start|stop`.
  `--parent-launch <id> --letter <x>` adds a helper researcher to an existing launch.
- Event watcher: `python3 -u /private/tmp/claude-501/s/774433650864/scratchpad/watch.py`
  prints hub events of `lab-6ac991` (edit `L` for other launches). Run it in the background
  and filter for `FAIL|TASK .* open|FINDING|experiment_finished|AGENT .* (stopped|error)`.

## Your jobs
1. **Watch `lab-6ac991`.** Keep 1-3 tasks open; never let the director close a task a running
   researcher holds. If an agent crashes or stalls >15 min with no stream/events, find out why
   (runner status, agent stream) and fix it: steer it, or patch code (`lab/`) and redeploy the
   lab app (the runner can be redeployed while launches run). Note: a crash is a retry under the
   same exp_id; a run that finished ok and is changed is a new experiment.
2. **Kaggle problems.** Two Pi agents are building the Kaggle plumbing, do not duplicate them:
   - `mega-banana` (Murmur): brief `lab/briefs/7-siclink.md`, writes `lab/kaggle/STATUS.md`.
   - `complete-petunia` (Murmur): brief `lab/briefs/8-wildfire.md` (backup competition
     `mesogeos-plus-one`), writes `lab/problems/MEDITWIN_STATUS.md`.
   They report DONE to `true-bench`; check their STATUS files instead. When SiClink is done,
   review it (the baseline really scored on Kaggle, `/submit` refuses any candidate whose local
   score does not beat the live public #1 except one calibration submission) and launch it:
   `launch.py start --problem siclink --kaggle-url <url> --population 3 --hours <until 20:00 UTC>`.
   The user has already approved the SiClink launch. Launch wildfire only if SiClink is blocked or
   the user asks.
3. **User's rule:** an agent may submit to Kaggle only a candidate whose local validation
   already beats the current public #1 (SiClink 59.88453, MeDiTwin 0.91903). Kaggle scores ~5
   submissions a day.
4. GPU budget: keep the gateway at 2 GPUs total across launches.

## Escalate
Message `true-bench` over Murmur only for a decision the user must make or something you cannot
fix. Otherwise act and report in your pane.
