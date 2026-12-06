# Lab hub + Snap + zs CLI core: status

Owner: brief 2 (`lab/hub/`, `lab/zs/` entry + `cmd_loop`, `cmd_task`, `cmd_finding`, `cmd_agents`).

## What works

**Hub** (`zslab-hub`, deployed at
https://stiven-martinez--zslab-hub-api.us-east.modal.run)

- FastAPI ASGI endpoint on one container (`max_containers=1`, asyncio lock around
  every write), auth via `X-Zerosearch-Token` (`/` and `/health` exempt).
- Storage: Volume `zslab` mounted at `/zslab` with append-only JSONL under
  `/zslab/hub/` (`agents`, `tasks`, `findings`, `gates`, per-agent loop logs,
  streams and messages) plus `modal.Dict zslab-hub-state` for id/seq counters.
  A background thread commits the volume every 2 s.
- Routes: `GET /loop`, `GET /loop/<agent>`, `POST /loop/<agent>/done`,
  `POST /gate/experiment`, `GET/POST /agents`, `POST /agents/<id>/status`,
  `GET/POST /tasks`, `GET /tasks/<id>`, `POST /tasks/<id>/claim|close`,
  `GET/POST /findings`, `POST/GET /agents/<id>/stream`, `POST/GET
  /agents/<id>/messages`, `POST/GET /events`, `GET /health`.
- `POST /loop/<agent>/done` builds the Snap state from the step definition
  (role overrides applied), the entry, this cycle's log and the agent's task,
  and asks one noul per criterion. All must be >= `threshold` (from loop.yaml)
  to pass; failed criteria come back as `[{name, question, p_yes}]`. Passing
  entries are appended to the notebook; a passing `reflect` increments the
  cycle and resets the checklist.
- `POST /gate/experiment` asks one noul per required step:
  `orient` + `hypothesis` this cycle, and after a previous allowed experiment
  also `check_x`, `diverge`, `data`, `reflect` since that experiment (allowed
  gates are recorded in `gates.jsonl`; a retry of the same `exp_id` is not a new
  experiment). Returns `{allow, missing: [{step, question, p}], reason, p,
  answers}`.
- Tasks and findings use Snap for novelty (`novel` noul + `closest` choice;
  findings add the `wedge` noul). Duplicates are rejected with a pointer to the
  closest existing id. Context is truncated with `snap.fit` (~800K chars).

**Snap** (`lab/hub/snap.py`): `decide(state, questions, images=None)`, the only
Snap caller, with 429/5xx retries and exponential backoff, `None` + a logged
reason on failure; `fit(items, max_chars)` for the novelty context.

**CLI** (`lab/zs/`): `zs` entry auto-discovers `cmd_*.py`; `zslib.py` loads
`/opt/zslab/config.json` (override `ZSLAB_CONFIG`) and provides `hub(...)`.
Implemented `zs loop status|done`, `zs task create|list|show|claim|close`,
`zs finding post|list`, `zs agents [list]|register|status`. Failed loop entries
print each failed criterion.

## How it was tested

- `modal deploy lab/hub/app.py` (image ships `lab/loop/` at `/loop` and
  `snap.py`).
- `modal run lab/hub/smoke.py` (Modal app `zslab-hub-smoke`, with the
  `zerosearch-token` secret, so no token is read locally). It registers an
  agent, has Snap reject a vague hypothesis entry and accept a concrete one,
  confirms the gate reports `missing: orient` then allows after orient, confirms
  a second experiment requires `check_x/diverge/data/reflect` since the first,
  rejects a duplicate task and finding, and round-trips a stream and a message.
  Last run: `SMOKE PASS`.
- Locally: `python3 -m py_compile` on every file and `zs --help` for each
  command group (parsers/dispatch only; the CLI talks to the hub from a sandbox
  where the token exists).

## Left / notes

- `lab/loop/` is baked into the hub image: redeploy after pane 1 edits
  `loop.yaml`. The final loop (check_x titled "Check the feed", director
  hypothesis override with direction_named/expected_result/mind_changer) is
  deployed; `GET /loop` was confirmed to return the override.
- The CLI commands were not run against the live hub from a sandbox in this
  pass (that needs the token inside Modal); the routes they call are covered by
  the smoke test.
- The extension/runner wiring that consumes `GET /loop/<id>` and the gate's
  `missing` list belongs to the runner/Pi pane.
