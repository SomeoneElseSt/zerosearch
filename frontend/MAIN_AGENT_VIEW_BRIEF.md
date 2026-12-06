# Fix: the "Main agent" page gives the user no visibility

Web frontend only: `frontend/static/` (app.js, style.css, index.html) and, if needed,
`frontend/app.py`. Deploy with `cd frontend && uv run --with modal modal deploy app.py`
(deploy only; never `modal run`). Bump the `?v=` numbers in index.html. Do not touch other
apps. Check the result in the browser with Chrome DevTools MCP (screenshot it) before
reporting. Report to woolly-gong over Murmur when done.

## Context: what the system is now
We switched to **director mode**: the main orchestrator is a Pi agent (SubQ Savant) with id
`<launch_id>-main`. It has no GA. Sub-agents send reports; the main agent reads them and acts.
Hub event kinds you'll see (via `/api/events`):
- `agent_spawned` (main has `payload.role == "main"`; sub-agents have `direction` title in
  payload), `agent_finished`, `agent_killed`
- `report` (sub-agent → main: `payload.text`, `payload.exp_id`), `finding`
  (`payload.title`, `payload.summary`), `candidate_submitted`, `verdict`
- main agent's actions: `main_spawn {title, brief, model}`, `main_steer {agent_id, message}`,
  `main_kill {agent_id, reason}`, `main_verify {agent_id, exp_id}`; `nudge {by:"main_agent"}`
- plumbing: `orchestrator_lease`, `progress`, `goal_check`, `llm_429`, `skill_injected`, …
- Main agent's own words: its session transcript is persisted under
  `/runs/<launch>-main/session/` (see `orchestrator/core.py` `_append_transcript` /
  `_persist_session` for the exact paths); the hub serves run files
  (`/api/runs/<agent_id>/<exp>/file?path=` or similar — check `hub/app.py`). Use it if it's
  reachable; otherwise show events only.

## What's wrong (user's words: "what is it supposed to tell me? Is the top the latest? The
commands are so cryptic. As a user it gives me no visibility")
1. Mixes all launches. Old run's 36 agents + the new rehearsal together.
2. Feed order is unclear; no "newest" marker; entries are plumbing (`orchestrator lease
   {json}`, `seed · skills:`) instead of meaning.
3. Header still says "GA · population control", "687 decisions", "crossovers, skill
   mutations" — wrong for director mode.
4. Agent list: every row says "thinking…"; non-agents (`operator`, `woolly-gong`,
   `orchestrator`) listed as research agents; main shows as "launch 37d1d1a9-main".

## What it should be
- **Scope to the latest launch by default** (launch id = prefix of agent ids; latest =
  newest `agent_spawned`), with a small launch picker to view older ones.
- **Main agent panel = a readable story, oldest at top → newest at bottom**, auto-scrolled
  to the bottom, with a sticky "Latest" pill/jump button when scrolled up. Each item is one
  plain-English sentence plus optional detail on expand:
  - "📥 Agent 3 reported: <first line of text>" (report/finding/submission/verdict)
  - "🧠 Orchestrator spawned Agent 4 — <title>" (main_spawn, brief on expand)
  - "🧭 Orchestrator steered Agent 2: <message>" / "✖ killed Agent 5: <reason>" /
    "🔬 Orchestrator asked to verify <exp> of Agent 3" / "✅/❌ Verdict for …"
  - If the main agent's transcript text is available, interleave its turns as
    "💬 Orchestrator: <its words>" (collapsed to ~3 lines, expandable).
  - Plumbing kinds hidden by default behind a "Show system events" toggle.
- **Header**: "Orchestrator (SubQ Savant)" + live status (thinking / waiting for reports /
  down) + counts for this launch: agents running, reports received, actions taken.
- **Agent list**: only real agents of the launch (ids starting with `<launch>-`), main
  pinned first as "Orchestrator". Each row: status dot (running / finished / killed), the
  agent's direction title, and its latest activity in words + age ("reported 2m ago: 66%
  coverage", "running experiment gps-v2 (L4) 40s", "finished"). Never a bare "thinking…".
- Keep the existing visual style, fonts, colors, slim scrollbars and the display-only
  agent-id prettifier ("Agent N").
