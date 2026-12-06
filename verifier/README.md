# zerosearch-verifier

Renders + judges candidates; defines dev/hidden tiles. App: `zerosearch-verifier`.
Contract: `ARCH.md`. Everything on Modal (`uv run modal run app.py --<flag>`).

## Layout

- `app.py` — Modal app: `pick_tiles`, `exec_run_py` (dev mirror of the gateway
  worker), `inspect_and_render` (floors + gsplat flythrough, L4),
  `render_champion_at`, `verify` (orchestrator entry point), `stage_baseline`,
  `test_llm`, `show_state`.
- `floors.py` — code floors: splat loads, registered fraction, camera layout
  consistent with GPS extent **after 7-dof similarity alignment** (pose frames
  are normalized — never compare raw units to meters), render not blank.
- `render.py` — Inria-3DGS ply loader + verifier-chosen flythrough: camera
  centers ordered along the dominant PCA axis, small extent-relative lateral
  offset, look along tangent.
- `judge.py` — binary LLM-vision judges. Panel = 3 Modal Shared-Endpoint
  vision models (GLM-5.3-Flash, Qwen3.8-Max-VL-Thinking, Kimi-K3.1-Pro), one
  vote each, majority. Checklist per sampled frame + randomized A-vs-B vs
  champion. Judges are thinking models: `max_tokens` must be ~300.
- `baseline/run.py` — baseline candidate (agent contract): GPS farthest-point
  subsample → VGGT poses + pointmap → ~3000-iter gsplat → `out/splat.ply` +
  `cameras.json` + `method.md`. Deliberately simple; meant to be beaten.
- `config.py` — all constants/thresholds/endpoints.

## Interfaces (live)

- Gateway: `modal.Function.from_name("zerosearch-gateway", "run_experiment")
  .remote(agent_id, exp_id, gpu, timeout_s, tiles, allow_hidden=True)` — worker
  runs `<runs-vol>/<agent>/<exp>/run.py --tiles <csv> --work-dir <dir>`; outputs
  at `<agent>/<exp>/out/`. verify() copies run.py to `<agent>/<exp>--v<i>/`
  first so submissions aren't clobbered.
- Hub: `POST https://stiven-martinez--zerosearch-hub-api.us-east.modal.run/events`,
  header `X-Zerosearch-Token` (Modal Secret `zerosearch-token`, env
  `ZEROSEARCH_TOKEN`). Emitted: `verdict` `{pass, beats_champion, rating, ...}`
  (hub computes the leaderboard rating) and `promoted` `{exp_id}` when a
  candidate beats the champion.
- Volumes: `cityzero-sf` ro `/data` (tiles), `zerosearch-runs` rw `/runs`
  (agent code/outputs + `dev_tiles.json` public), `zerosearch-private` rw
  `/private` (`hidden_tiles.json`, `state.json` Elo/champion, `renders/`),
  `zerosearch-weights` ro `/weights` (HF snapshots; worker sets `HF_HOME`).

## Benchmark tiles

The development manifest is `zerosearch-runs:/dev_tiles.json`. The verifier reads
the evaluation manifest from `zerosearch-private:/hidden_tiles.json`. Both contain
six matched, spatially separated tiles. See [the selection report](tiles/REPORT.md)
for the development IDs, maps, and reproducible method.

## Run

```bash
cd verifier
uv run modal run app.py --llm         # ping the 3 judge endpoints
uv run modal run app.py --baseline --tile tile-0004   # stage+run baseline e2e
uv run modal deploy app.py            # deploy app (verify() callable by name)
```

verify() from anywhere (once deployed):
`modal.Function.from_name("zerosearch-verifier", "verify").remote(agent_id, exp_id)`

## Privacy / leak controls

- Hidden re-runs (`verify_exec`) write only to `zerosearch-private`
  (`/private/verify/<agent>/<exp>--v<i>/` incl. run.log); `zerosearch-runs` is
  mounted read-only there.
- Hub `verdict` events carry only `{pass, beats_champion, rating, reason}` —
  never tile ids, paths, or log tails. Full detail (tile ids, judge answers,
  stderr) lands in `/private/verify_detail/<agent>/<exp>.json`.
- Verify re-runs are billed to the verifier's own accounting
  (`verify_cost_usd`), not the agent's $30.
- Judges: Modal Shared Endpoints only; no external API keys.
