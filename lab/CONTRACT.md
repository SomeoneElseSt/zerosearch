# zerosearch lab: the research-loop harness (contract)

A new, separate harness that runs alongside the live platform. Every component built
in parallel reads this file. Change it only by telling the reviewer (the Claude
session that wrote it); do not silently diverge.

## The idea in one paragraph
There is ONE researcher: one persona, one research loop, one Pi extension. The
director and the researchers are copies of that researcher; the only difference is
the director's "Research" step (it creates tasks instead of running experiments).
Editing `lab/loop/loop.yaml` changes every agent. Whether a step is done, whether an
agent may run an experiment, and whether a task/finding is novel are decided by the
**SubQ Snap decision model**, not by code checks. Flat: one director + N researchers.
Researchers never spawn agents. No recursion.

## The research loop (`lab/loop/loop.yaml` is the source of truth)
1. `orient` — reread notebook, own task, parent/related tasks (what to do and NOT do).
2. `hypothesis` — write the idea and the expected outcome before running anything.
3. `research` — researcher: run the experiment. Director: create/close tasks.
4. `look` — examine actual outputs (renders, failure cases), compare with the hypothesis, say why.
5. `check_x` — `zs feed`: read the X feed since last check + colleagues' new findings; note takeaways.
6. `diverge` — new/borrowed ideas, mix two; read more on the best 1-2 (`zs lit`, Perplexity).
7. `data` — is the data the problem? new source / augmentation? A reasoned "no" is fine.
8. `reflect` — notebook entry; decide continue / pivot / propose a new task / stop.
Then the cycle number increments and it repeats.

`loop.yaml` shape:
```yaml
version: 1
steps:
  - id: hypothesis
    title: Hypothesis
    instructions: |        # injected into the agent when it enters the step
      ...
    skills: [lit-review]   # optional: files under lab/loop/skills/<name>/SKILL.md injected with it
    criteria:              # Snap noul questions; ALL must pass (p_yes >= threshold) to complete the step
      testable: "Does the entry state a specific, testable claim about what will happen?"
      expected_outcome: "Does it state an expected result (a number, a visible effect) that could be wrong?"
    role_overrides:        # optional per-role replacement of instructions/criteria
      director: {instructions: "...", criteria: {...}}
threshold: 0.5
gates:
  experiment:              # asked before any GPU experiment runs (gateway calls the hub)
    ready: "Given this cycle's loop log, has the agent done orient and written a hypothesis this cycle, and (if this is not its first cycle) completed check_x, diverge, data and reflect since its last experiment?"
```

## Modal apps and storage (all NEW names; never touch live apps)
| What | Modal app | Folder |
|---|---|---|
| Lab hub (tasks, findings, loop state, Snap, streams, chat) | `zslab-hub` | `lab/hub/` |
| X feed pool | `zslab-feed` | `lab/feed/` |
| Runner (director + researchers in Sandboxes) | `zslab-runner` | `lab/runner/` |
| GPU gateway copy, max 2 GPUs | `zslab-gateway` | `lab/gateway/` |
| Web UI (chat, checklist, findings board) | `zslab-web` | `lab/web/` |

- State: `modal.Dict` names prefixed `zslab-` (e.g. `zslab-hub-state`, `zslab-gpu-slots`). NEVER reuse a `zerosearch-*` Dict (sharing `zerosearch-gpu-slots` would steal the live run's GPUs).
- Volume `zslab` (create_if_missing) for hub data, notebooks, transcripts. Experiments still write to `zerosearch-runs` under `/runs/<agent_id>/...`; lab agent ids start with `lab-` so they never collide.
- Data volume `cityzero-sf` read-only, as today.
- Secrets: `zerosearch-token` (auth header `X-Zerosearch-Token`, same as the live hub), `subq-api` (env `SUBQ_API_KEY`, used for Savant AND Snap), `pi-modal-proxy-token`, `perplexity-api`.

## SubQ Snap (decision model)
`POST https://api.subq.ai/v1/systemone`, `Authorization: Bearer $SUBQ_API_KEY`, body
`{model: "subq-snap-latest", state: <text|object|array>, questions: {name: {type: "noul"|"choice"|"score", instructions, criteria}}, images?: [...]}`.
Answers: noul -> `{noul: p_yes}`; choice -> `{choice, probabilities, confidence}` (2-2500 options); score -> `{score, ...}`.
Limits: 384K-token context (request fails near it — keep `state` under ~250K tokens ≈ 1M chars), up to 256 questions, up to 16 images.
Snap returns NO prose: feedback to agents = the names + texts of the failed criteria.
Only `lab/hub/snap.py` calls Snap (one function, `decide(state, questions, images=None) -> dict | None`, returns None on error and logs why). Docs: https://docs.subq.ai/markdown/endpoints/decisions-api.md

## Lab hub HTTP API (`zslab-hub`, auth header `X-Zerosearch-Token`)
Agents: `id` like `lab-<launch>-director` / `lab-<launch>-r07`, `role` director|researcher.
- `GET /loop` -> parsed loop.yaml (the hub ships a copy of `lab/loop/`).
- `GET /agents` -> `[{id, role, task_id, status, cycle, steps_done: [step ids this cycle], current_step, started_at}]`
- `POST /agents` `{id, role, task_id}` (runner registers) ; `POST /agents/<id>/status` `{status}`
- `POST /loop/<agent_id>/done` `{step, entry}` -> Snap judges `entry` (+ this cycle's log, the agent's task) against the step's criteria. -> `{ok: bool, failed: [{name, question}], next_step, cycle}`. Passing appends to the notebook. Steps can be completed in any order; after `reflect` passes the cycle increments and steps reset.
- `GET /loop/<agent_id>` -> `{cycle, steps_done, current_step, log: [{t, cycle, step, entry, ok, failed}]}`
- `POST /gate/experiment` `{agent_id, exp_id}` -> Snap, one noul per required step over the cycle log -> `{allow: bool, missing: [{step, question, p}], reason}`. Called by `zslab-gateway` before running anything.
- Tasks (the task graph): `POST /tasks` `{title, brief, source_task_ids: [...], created_by}` -> Snap novelty vs existing tasks: noul `novel` + choice `closest` over existing task ids (+ `none`) -> `{ok, task_id}` or `{ok: false, duplicate_of, p_novel}`. `GET /tasks`, `GET /tasks/<id>` (includes parents read-only), `POST /tasks/<id>/claim` `{agent_id}`, `POST /tasks/<id>/close` `{agent_id, outcome}`. Task status: open|claimed|closed.
- Findings: `POST /findings` `{agent_id, task_id, title, summary, exp_id?}` -> Snap: noul `novel` vs existing findings, noul `wedge` ("does this change what the team should believe or do next?"), choice `closest` -> stored with `{novel, wedge, duplicate_of}`; duplicates are rejected with a pointer. `GET /findings?novel=1`.
- Novelty context budget: send titles + summaries (≤400 chars each), newest first, truncated to ~1M chars total.
- Chat / live view: `POST /agents/<id>/stream` `[records]` (runner appends raw Pi RPC records, batched) ; `GET /agents/<id>/stream?after=<seq>` -> `{records: [{seq, t, record}], last_seq}` ; `POST /agents/<id>/messages` `{text, from: "operator"}` ; `GET /agents/<id>/messages?after=<seq>` (runner polls and delivers as a Pi steer).
- `GET /health`.

## Agent CLI `zs` (lab version, `lab/zs/`)
Entry `lab/zs/zs` (python3, stdlib only) auto-discovers `lab/zs/cmd_*.py`; each module exposes `register(subparsers)`. Config from `/opt/zslab/config.json` `{hub_url, gateway_url, feed_url, agent_id, role, task_id}`; token from env `ZEROSEARCH_TOKEN`.
- hub pane owns `cmd_loop.py` (`zs loop status`, `zs loop done <step> "<entry>"`), `cmd_task.py` (`zs task create|list|show|claim|close`), `cmd_finding.py` (`zs finding post|list`), `cmd_agents.py`.
- feed pane owns `cmd_feed.py` (`zs feed [-n 10]`, `zs feed open <post_id>`).
- runner pane owns `cmd_experiment.py` (`zs experiment run ...` -> lab gateway, same flags as the live `zs`), plus copies of `zs lit ...`, `zs shared`, `zs runs` from `orchestrator/zs` into `cmd_lit.py`/`cmd_runs.py`.

## Pi side (`lab/agent/`)
- `lab/agent/persona.md`: the one researcher persona; `{role}`, `{task}`, `{problem}` placeholders.
- `lab/agent/extensions/research-loop.ts`: on session start and after each `zs loop ...` call, fetches `GET /loop/<agent_id>`; injects the current step's instructions + skills into context when the step changes; shows the checklist in the footer via `footer-host.ts` (copy from `sandbox/agent/extensions/`). It never decides anything itself. On a failed `zs loop done` or a `loop_gate` refusal it injects "You have not sufficiently done <step>. Missing: <criteria>" into the agent.

## Feed (`zslab-feed`)
Scheduled function every 15 min pulls Hugging Face trending papers (`huggingface.co/api/daily_papers?sort=trending`) , arXiv newest (`rss.arxiv.org/rss/cs.CV+cs.GR+cs.RO`), Bluesky researcher posts (public AppView), Hacker News top, Reddit r/MachineLearning + r/computervision hot, GitHub trending; no keys; sampling weighted by hotness x recency across sources; dedupe into a pool. Web endpoint: `GET /feed?agent_id=&n=10` -> random sample of posts this agent has not seen (marks them seen); `GET /feed/post/<id>` -> post + resolved links (arXiv abstract when the link is arXiv).

## Rules for every component
- Never change, redeploy, restart or `modal run` the live apps (`zerosearch-*`, verifier). Never `modal app stop`. Use only the `zslab-*` names above. Deploy your own app with `modal deploy`; test functions with throwaway app names.
- Never read or print secrets (.env, auth files, keys). Anything needing a token runs inside Modal.
- Never read or expose the verifier's hidden tiles (`zerosearch-private`) to agents.
- Do not edit existing folders (orchestrator/, gateway/, hub/, sandbox/, verifier/, frontend/). Import or copy from them into `lab/`.
- Python: uv, flat code, early returns, small functions, no mocks, no try/except where an explicit check will do. TS: pnpm.
- Do not commit. Ask before installing anything on the local machine (installing inside Modal images is fine).
- When done: write `lab/<component>/STATUS.md` (what works, how you tested it, what is left) and reply DONE.
