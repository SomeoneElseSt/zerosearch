# zerosearch architecture & contracts

Everything runs on Modal. Read PROBLEM.md first. This file is the contract between components built by different agents — change it only by messaging woolly-gong over Murmur first.

## Components (each its own folder + Modal app)

| Folder | Modal app | Owner | What |
|---|---|---|---|
| `hub/` | `zerosearch-hub` | Devin "hub" | ASGI web endpoint + storage: event log, population, novelty archive, budgets, kill switch |
| `gateway/` | `zerosearch-gateway` | Devin "hub" | `run_experiment` Function: the only way agents get GPUs |
| `verifier/` | `zerosearch-verifier` | Devin "verifier" | renders + judges candidates; defines dev/hidden tiles |
| `orchestrator/` | `zerosearch-orchestrator` | Devin "orchestrator" | spawns Pi agents in Sandboxes, GA selection, skills, goal checker, watchdog |
| `frontend/` | served by hub or own app | Devin "frontend" | ARTEX-style timeline + metric curve |
| `image/` | — | Devin "image" | prebuilt GPU image (gsplat, COLMAP, GLOMAP, VGGT, MASt3R, PIL…) |
| `sandbox/` | — | done | Pi-in-Sandbox launcher (`sandbox/launch.py`) |
| `gpu/` | — | done | read benchmarks, tile repack |

## Storage
- Volume `cityzero-sf` (read-only for everyone except repack): images, `/tiles/`, coordinates.
- Volume `zerosearch-runs`: `/runs/<agent_id>/<exp_id>/` agent code + outputs. Agents write here.
- Volume `zerosearch-hub`: hub's append-only `events.jsonl`, `archive/`, snapshots.
- Volume `zerosearch-private` (verifier only, never mounted in agent sandboxes): `hidden_tiles.json`, judge renders.

## Event schema (hub) — one JSON object per line
```
{t: ISO8601, agent_id, parent_id|null, kind, gpu_type|null, gpu_count, cost_usd, payload: {...}}
```
kinds: `agent_spawned, agent_finished, agent_killed, idea, experiment_started, experiment_finished, candidate_submitted, verdict, promoted, finding, nudge, skill_injected, budget_exceeded, killswitch, gpu_decision`.

## Hub HTTP API (auth: header `X-Zerosearch-Token` = Modal Secret `zerosearch-token`)
- `POST /events` append event → `{ok}`
- `GET /events?since=<t>&agent_id=&kind=` → list
- `GET /agents` → population with status, skills, island, spend, best verdict
- `POST /archive` `{agent_id, title, summary, tags}` ; `GET /archive/search?q=` → near-duplicate check + reading others' traces
- `GET /budget/<agent_id>` → `{spent, cap: 30}`
- `POST /killswitch` `{on: bool}` ; `GET /killswitch`
- `GET /leaderboard` → candidates with pass/fail and rating

## Gateway: `run_experiment(agent_id, exp_id, gpu: "L4"|"L40S"|"A100-80GB"|"H100", timeout_s<=1800, tiles: [tile_id], justification: str)`
- Agents REQUEST a GPU size with a short justification (experiment size: images, expected minutes). The gateway decides grant / downgrade / queue from capacity (≤8 total) and remaining budget. Defaults: proxy-tile/basic → L4; mid → L40S; A100/H100 only for scale tests of runs that already passed the verifier. Every decision is logged as a `gpu_decision` event (`payload: {requested, granted, reason}`).
- Runs `/runs/<agent_id>/<exp_id>/run.py` in the prebuilt image with `cityzero-sf` mounted read-only at `/data` and the exp dir at `/work`.
- Enforces: killswitch, agent budget (estimate cost before, record actual after), **global semaphore ≤8 GPUs** (modal.Dict counter), dev tiles only (rejects hidden tiles).
- Logs `experiment_started/finished` with cost. Returns `{status, stdout_tail, outputs: [paths], cost_usd}`.

## Candidate contract (what an experiment produces for judging)
In `/work/out/`: `splat.ply` (3DGS), `cameras.json` (`{image_name: {qvec, tvec, fx, fy, cx, cy, w, h}}` for every image it registered), `method.md` (what it did). Plus `run.py` must be re-runnable on any tile list given as `--tiles`.

## Verifier: `verify(agent_id, exp_id)`
1. Re-runs the agent's `run.py` itself on hidden tiles (never trusts agent outputs for promotion).
2. Code floors (fail fast): splat loads; registered fraction ≥ threshold; cameras not degenerate (spread consistent with the GPS extent after similarity alignment — sanity only, not a score); render not blank.
3. Renders a fixed flythrough it chooses (paths along registered camera trajectories + offsets).
4. LLM vision judges, **binary only**: checklist (coherent geometry? no floaters/smears? looks like a real street?) and A-vs-B vs current champion with randomised order; 3 votes, majority.
5. Emits `verdict` event: `{pass: bool, beats_champion: bool}` to the agent; rating update (from A-vs-B) kept in hub for the curve. Agents see only pass/fail.

## Orchestrator
Population of Pi agents (DeepSeek Flash via Modal Model API) in Sandboxes; islands; parent selection from leaderboard + novelty; idea-level crossover; random skill injection (mutation) from `skills/`; explore→exploit annealing toward the deadline; goal checker (met / not yet / impossible) after each agent turn; watchdog nudges/kills agents stalled > 5 min; contrarian skill injected when the curve plateaus. Respects killswitch and budgets.

## Attention events (things only Steve can fix)
kind `attention`, payload `{source, severity: warn|critical, message, fix}`. Post on: external service 401/402/403 or quota/credit exhaustion (SubQ, Modal Model API, Perplexity, GitHub auth), Modal payment/GPU-limit errors, a component crash-looping, spend watcher thresholds (50%/80%/100% of cap). NOT for ordinary 429s, experiment failures or rate-limit backoff. CLI: `zs attention "<msg>" --source subq --severity critical --fix "top up credits"`. Dedupe: same source+message at most once per 30 min. The frontend shows unresolved ones as a banner; woolly-gong pushes them to Steve.
