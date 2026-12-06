# Brief 6: the web UI (chat per agent, loop checklist, findings board)
Read `lab/CONTRACT.md` first. You own `lab/web/`. Look at `frontend/` for the existing style (do not edit it) and at `frontend/MAIN_AGENT_VIEW_BRIEF.md`.

Build Modal app `zslab-web` (`lab/web/app.py`, FastAPI serving static files + a small proxy to the lab hub so the browser never holds the token; secret `zerosearch-token`).
Views, in one page:
1. Agents column: each agent (director first) with its 8-step loop checklist for the current cycle (done / current / not yet), cycle number, task title, status.
2. Chat window for the selected agent (like ARTEX / a normal chat): its live thinking, text, tool calls (collapsed, expandable) and results from `GET /agents/<id>/stream?after=` (poll ~1.5 s or SSE); step completions and Snap rejections shown inline as small system lines (from `GET /loop/<id>` log). An input box at the bottom: sends `POST /agents/<id>/messages` (operator steer) and shows it in the thread.
3. Findings board: novel findings front and center, wedge findings highlighted, duplicates hidden (toggle to show). Click -> task + agent.
4. Task graph: list/tree of tasks with parent links and status.
Make it work at laptop width; keep it light. Test against the deployed lab hub (URL in `lab/hub/STATUS.md` when pane 2 finishes); until it is up, build the UI and wait for it — no fixtures or fake data. Deploy `zslab-web`, open it with the Chrome DevTools MCP, screenshot it.
Write `lab/web/STATUS.md` with the URL. Reply DONE.
