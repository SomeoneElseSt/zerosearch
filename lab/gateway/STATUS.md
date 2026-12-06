# STATUS: lab gateway + experiment/lit/runs CLI

## What works

### `lab/gateway/` (`zslab-gateway`, deployed)
- `lab/gateway/app.py` is a copy of `gateway/app.py` with a documented, minimal diff
  (see the docstring at the top of the file):
  - `APP_NAME = "zslab-gateway"`, hub app `zslab-hub`.
  - `MAX_GPU_SLOTS = 2`, `MAX_GPU_COUNT = 2`.
  - Own Dicts `zslab-gateway-state` / `zslab-gpu-slots`; the live
    `zerosearch-hub-state` / `zerosearch-gpu-slots` are never touched.
  - Only agent ids starting with `lab-` are accepted (`invalid_agent` otherwise).
  - Before a non-preflight run: `POST <hub>/gate/experiment {agent_id, exp_id}`.
    `allow: false` -> refused with status `loop_gate`, the hub's reason and its
    `missing: [{step, question, p}]` list passed through unchanged, so the Pi
    extension can tell the agent exactly which steps to finish.
    Fails closed when the hub is unreachable or returns a Snap error; the
    refusal is logged to `gateway_log.jsonl` and no GPU slot is taken.
  - Hidden-tile rejection is byte-for-byte the original logic (the
    `zerosearch-private` volume is mounted read-only only for that check).
  - Experiment runs still use the shared `zerosearch-runs` volume and the
    `zerosearch-weights` model cache; lab ids (`lab-...`) never collide.
  - `lab/gateway/exp_files.py` is an unchanged copy of `gateway/exp_files.py`.
- Deployed URL: https://stiven-martinez--zslab-gateway-api.us-east.modal.run
  (`modal deploy lab/gateway/app.py`).

### `lab/zs/` (my three modules)
- `cmd_experiment.py`: `zs experiment run --exp-id E --tiles t1[,t2] [--gpu L4]
  [--timeout N] [--preflight]` and `zs experiment status <call_id>`. Ports the
  live CLI (`experiment_files` upload, preflight rules, polling) and points at
  `gateway_url` from `/opt/zslab/config.json` via `zslib` (`GATEWAY`,
  `AGENT_ID`, `request_json`, `fail`). On a `loop_gate` refusal it prints
  `not sufficiently done: <step> - <question>` per missing item, and both run
  and status end with `ZS_RESULT <compact JSON>`
  (`status, error, missing, call_id, cost_usd`) -- the only line the Pi
  extension parses.
- `cmd_lit.py`: `zs lit search|read|repos|repo` ported verbatim from
  `orchestrator/zs` (arXiv + Semantic Scholar + GitHub; no hub config/token).
- `cmd_runs.py`: `zs runs ls|get` and `zs shared ls|get`. The live versions go
  through the live hub because a sandbox mount can lag. The lab hub contract
  has no `/runs` endpoints, so these read the shared `zerosearch-runs` volume
  directly (read-only, `ZS_RUNS_DIR`, default `/runs`) with path-traversal
  guards. This never touches the live hub. Caveat: a file staged by the gateway
  seconds ago may need a retry; the agent's own writes are always visible.

## How it was tested
- `modal deploy lab/gateway/app.py` -> deployed (2 GPU slots, own Dicts).
- `lab/gateway/smoke.py` (throwaway app `zslab-gateway-smoke`, run with
  `modal run`, `zerosearch-token` secret, one real dev tile `tile-0000`):
  - registers the fake `lab-test-smoke` agent on the lab hub,
  - CPU preflight -> `status: ok`, `out/result.json` produced,
  - a real L4 run -> refused `status: loop_gate`,
    `error: "not sufficiently done: orient (p=0.0001), hypothesis (p=0.0002)"`
    (the hub's Snap answer), `missing: [{step: orient, ...}, {step: hypothesis, ...}]`
    passed through, `cost_usd: 0.0` and no GPU granted,
  - a non-`lab-` agent id -> `invalid_agent`,
  - `GET /slots` over HTTP with the token -> `{max: 2, used: [], free: 2}`.
  No GPU experiment was run.
- `lab/zs`: exercised through the real entry `python3 lab/zs/zs ...` with a
  throwaway config and `/runs` tree: `runs ls/get`, `shared ls/get`, `lit
  search` (live arXiv/S2 results), and `experiment run` against an unreachable
  gateway (clean JSON error, exit 1). The `loop_gate` printing was also tested
  against a local fake gateway returning a `missing` list: `experiment run`
  printed the `not sufficiently done: ...` lines and ended with the `ZS_RESULT`
  line (same for `experiment status`).

## What is left / notes
- The `lab-test-smoke` agent stays registered in the lab hub state (the hub has
  no delete route); it is inert.
- Runs/shared could switch to hub endpoints if the lab hub ever grows
  `/runs/...` read routes (the live hub has them); local reads are the
  read-only choice for now.
- `zs experiment run` has the same flags as the live CLI; the gateway's
  `justification` field is not exposed (parity with the live CLI).
