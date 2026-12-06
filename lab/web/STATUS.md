# STATUS: web UI (`zslab-web`)

URL: https://stiven-martinez--zslab-web-web.us-east.modal.run
Hub it talks to: https://stiven-martinez--zslab-hub-api.us-east.modal.run

## What works
- `lab/web/app.py` - Modal app `zslab-web`. FastAPI serves `static/` and proxies
  `/api/<path>` GET/POST to the lab hub, injecting `X-Zerosearch-Token` from the
  `zerosearch-token` secret server-side (the browser never holds the token). Hub URL from
  `ZSLAB_HUB_URL`, defaulting to the deployed hub. `/api/health` reports hub/auth config.
- `lab/web/static/` - one page, three columns (laptop width):
  - Agents: director first, each with status, task title, cycle and the 8-step loop
    checklist (done / current / not yet) from `GET /loop/<id>`.
  - Chat for the selected agent: live thinking, text, tool calls (collapsed, expandable,
    args + results), inline loop-log system lines (step completions and Snap rejections
    with the failed criteria names) and operator messages, merged by time from
    `GET /agents/<id>/stream`, `GET /agents/<id>/messages` and `GET /loop/<id>`. Input box
    posts an operator steer via `POST /agents/<id>/messages`. Polls ~1.5 s.
  - Findings board: novel first, wedge highlighted, duplicates hidden behind a toggle,
    click jumps to the task + agent. Task graph: tasks with parent links, status badges,
    claimer and brief.
  - Deep links: `#agent=<id>` and `#tab=tasks`.
- Handles both posted stream shapes: raw Pi RPC records and `{t, record}` wrappers.

## How it was tested
- Local uvicorn run: static page + `/api/health` + proxy error path (no hub configured).
- Against the deployed hub (real smoke-test agents, tasks, findings, streams):
  headless Chrome screenshots of the agents/chat view and the task graph, plus DOM checks
  (`--dump-dom`) confirming the deep-linked agent is selected. No fixtures or fake data.
- `modal deploy` twice; final deploy serves the version described above.

## What is left
- Chrome DevTools MCP could not be used for the screenshot: the shared chrome-profile is
  held by another pane's browser, so the MCP refuses to launch. Verified with headless
  Chrome instead. Re-check in a browser when the shared profile is free.
- Sending an operator steer from the UI was not exercised against the live hub (the
  messages route is covered by the hub's own smoke tests); the client posts the documented
  `{text, from}` body and shows the message once it comes back from the hub.
