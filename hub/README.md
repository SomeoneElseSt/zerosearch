# zerosearch hub + gateway

Two Modal apps implementing the ARCH.md contract:

| App | Endpoint | What |
|---|---|---|
| `zerosearch-hub` | `https://stiven-martinez--zerosearch-hub-api.us-east.modal.run` | event log, population, archive, budgets, killswitch, leaderboard |
| `zerosearch-gateway` | `https://stiven-martinez--zerosearch-gateway-api.us-east.modal.run` | `run_experiment`: the only way agents get GPUs |

Redeploy: `cd hub && uv run --with modal modal deploy app.py` (same in `gateway/`).
Stop: `modal app stop zerosearch-hub` / `zerosearch-gateway`.

## Auth

Every route except `GET /` needs header `X-Zerosearch-Token` = value of Modal
Secret `zerosearch-token` (env var `ZEROSEARCH_TOKEN` inside functions that have
the secret). On this machine the value is also at `~/.config/zerosearch/hub_token`
for local scripts — don't commit it.

## Hub routes

- `POST /events` — append one event `{agent_id, kind, parent_id?, gpu_type?, gpu_count?, cost_usd?, payload}` → `{ok, t}` (server stamps `t`)
- `GET /events?since=<iso>&agent_id=<id>&kind=<k>&limit=<n>` → `{events, count}` (most recent `limit`, default 1000)
- `GET /agents` → `{agents: [{agent_id, parent_id, status, island, skills, spent, cap, best_verdict, ...}]}`
- `POST /archive` `{agent_id, title, summary, tags}` → `{ok, id, near_duplicate, similarity, duplicate_of}`
- `GET /archive/search?q=<words>&limit=10` → `{results: [entry + similarity + near_duplicate], count}`
- `GET /budget/<agent_id>` → `{agent_id, spent, cap}` (cap $30, override via Dict key `budget_cap_usd`)
- `POST /killswitch` `{on: bool}` → `{ok, on}` ; `GET /killswitch` → `{on}`
- `GET /leaderboard` → `{champion, candidates: [{exp_id, agent_id, pass, beats_champion, rating, ...}]}` (Elo vs champion, start 1500, K=32). `verdict` events get `payload.rating` written back (post-update Elo) — use them for the metric curve.
- `GET /runs/<agent_id>/<exp_id>/files?subdir=out` → `{files: [...]}` ; `GET /runs/<agent_id>/<exp_id>/file?path=out/method.md` → file bytes (serves `zerosearch-runs`, e.g. method.md, splat.ply, renders)

Derived state (agents/spend/candidates/champion/archive index) folds out of the
event stream inside the single hub container. Raw log:
Volume `zerosearch-hub` → `events.jsonl`, `archive.jsonl`. Shared mutable state:
`modal.Dict` `zerosearch-hub-state`.

## Gateway

`run_experiment(agent_id, exp_id, gpu, timeout_s, tiles, gpu_count, allow_hidden, queue_wait_s, justification)`

- `gpu`: `"cpu"` (tests only) or `"L4"|"L40S"|"A100-80GB"|"H100"`, optionally `"<type>:<n>"` (n ≤ 4) or separate `gpu_count`.
- **GPU decision policy** (ARCH.md): proxy-tile/basic → L4, mid → L40S, A100/H100 only for agents with a prior passing `verdict`; every decision logged as `gpu_decision` event `{requested, granted, reason}`.
- Enforcement order: killswitch → hidden-tile rejection (ids from `zerosearch-private:/hidden_tiles.json`; `allow_hidden=True` for verifier) → tile validation (`/data/tiles/tiles.json` when present) → run.py exists → budget (est = rate×count×timeout) → global ≤8-GPU semaphore (`modal.Dict zerosearch-gpu-slots`, leased slots, stale leases auto-reclaimed).
- Rates (`modal billing rates`): L4 $0.74/h, L40S $1.99/h, A100-80GB $2.69/h, H100 $4.29/h, cpu flat $0.10/h.
- Returns `{status, stdout_tail, outputs, cost_usd, seconds, call_id, granted_gpu, gpu_name, events_logged}`. Statuses: `ok, error, timeout, crashed, killswitch, budget_exceeded, gpu_unavailable, rejected_hidden_tiles, unknown_tiles, no_run_py, invalid_gpu`.
- Emits `experiment_started` / `experiment_finished` (with `cost_usd`) to the hub.

### Experiment contract

Agent writes to Volume `zerosearch-runs` at `<agent_id>/<exp_id>/run.py`
(volume root is mounted at `/runs` in workers). Worker runs:

    python run.py --tiles <comma-joined> --work-dir /runs/<agent>/<exp>

cwd = the exp dir; env: `ZEROSEARCH_TILES`, `ZEROSEARCH_AGENT_ID`,
`ZEROSEARCH_EXP_ID`, `DATA_DIR=/data` (cityzero-sf, read-only),
`WORK_DIR`, `HF_HOME=/weights/hf`. Write artifacts to `out/` (the `outputs`
return field lists `out/*` paths); full log lands in `run.log`.

## Clients

Python (inside a Modal function/sandbox with the `zerosearch-token` secret, or
locally with the token in env):

```python
import json, os, time, urllib.request

HUB = "https://stiven-martinez--zerosearch-hub-api.us-east.modal.run"
GW  = "https://stiven-martinez--zerosearch-gateway-api.us-east.modal.run"
H = {"X-Zerosearch-Token": os.environ["ZEROSEARCH_TOKEN"],
     "Content-Type": "application/json"}

def post(url, body):
    r = urllib.request.Request(url, data=json.dumps(body).encode(),
                               headers=H, method="POST")
    return json.loads(urllib.request.urlopen(r).read())

def get(url):
    return json.loads(urllib.request.urlopen(
        urllib.request.Request(url, headers=H)).read())

post(f"{HUB}/events", {"agent_id": "a0", "kind": "finding",
                       "payload": {"note": "gps buckets look good"}})
print(get(f"{HUB}/events?kind=finding")["count"])
print(get(f"{HUB}/budget/a0"))

# submit + poll an experiment
call = post(f"{GW}/run", {"agent_id": "a0", "exp_id": "exp-1",
                          "gpu": "L4", "tiles": ["tile-0000"],
                          "timeout_s": 600,
                          "justification": "proxy tile, ~300 imgs"})["call_id"]
while True:
    r = json.loads(urllib.request.urlopen(
        urllib.request.Request(f"{GW}/run/{call}", headers=H)).read())
    if r.get("status") != "running":
        print(r["status"], r["cost_usd"], r["outputs"])
        break
    time.sleep(5)
```

curl:

```bash
TOKEN=$(cat ~/.config/zerosearch/hub_token)
HUB=https://stiven-martinez--zerosearch-hub-api.us-east.modal.run
GW=https://stiven-martinez--zerosearch-gateway-api.us-east.modal.run

curl -X POST $HUB/events -H "X-Zerosearch-Token: $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"agent_id":"a0","kind":"finding","payload":{"note":"hi"}}'
curl "$HUB/events?agent_id=a0" -H "X-Zerosearch-Token: $TOKEN"
curl "$HUB/leaderboard" -H "X-Zerosearch-Token: $TOKEN"

curl -X POST $GW/run -H "X-Zerosearch-Token: $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"agent_id":"a0","exp_id":"exp-1","gpu":"L4","tiles":["tile-0000"],"justification":"300 img proxy"}'
# -> {"call_id": "fc-..."};  GET $GW/run/fc-... (202 while running)
curl "$GW/slots" -H "X-Zerosearch-Token: $TOKEN"   # semaphore status
```

Orchestrator/verifier on Modal can skip HTTP and call the Function directly:
`modal.Function.from_name("zerosearch-gateway", "run_experiment").remote(...)`.

## Tested

E2E verified (see WORKING.md): POST/GET events, archive + search, killswitch
rejects runs, CPU experiment + 1×L4 experiment through the gateway with
`experiment_started/finished` + `gpu_decision` events and budget spend
recorded, slots released after run.
